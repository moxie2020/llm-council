"""Spending controls: cost estimation, reservations, limits and the cost ledger.

How a council run is paid for:

1. ``estimate_run`` works out a conservative *upper bound* for every call the
   run can make (all stages, reasoning allowance, chairman, title), using the
   live OpenRouter price list and the output-token caps that are also sent as
   ``max_tokens``. If any price is unknown, no bound exists and the run is
   blocked (``CostBoundError``).
2. ``reserve`` atomically checks the per-request, daily and monthly limits
   (counting other runs' reservations) and records the reservation. It runs
   inside a SQLite ``BEGIN IMMEDIATE`` transaction behind a process lock, so
   concurrent submissions cannot both squeeze under a limit.
3. During the run, ``RunTracker`` is consulted before every paid call: it
   computes the call's bound from the real prompt and refuses the call if the
   reservation cannot cover it. Unused budget is returned as calls finish.
4. After each call the provider-reported cost (``usage.cost``) is stored.
   Calls whose outcome is unknown (timeouts, server errors, interruptions)
   stay counted at their upper bound.

Nothing here can buy credits: the only OpenRouter account endpoints used are
read-only balance lookups.
"""

import asyncio
import json
import math
import sqlite3
from contextlib import contextmanager
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from . import models_catalog, settings_store, voting
from .config import (
    OPENROUTER_API_KEY,
    OPENROUTER_CREDITS_URL,
    OPENROUTER_KEY_URL,
    SPENDING_DB_PATH,
    TITLE_MODEL,
    WEB_SEARCH_MAX_PRICE_USD,
    base_model,
)
from .council import (
    ROUND_KINDS, build_brainstorm_prompt, build_chairman_prompt, build_challenge_prompt, build_ranking_prompt,
    build_title_prompt, round_messages, stage1_messages,
)
from .intelligence import CHAIRMAN_KEY
from .openrouter import SEARCH_RESULTS, json_tokens
from .run_context import with_project_context  # noqa: F401  (current_run re-exported for callers)

# Extra output tokens allowed when a reasoning effort is set for a model.
# Reasoning tokens are billed as output and count against max_tokens.
REASONING_ALLOWANCE = {
    "none": 0, "minimal": 1024, "low": 2048, "medium": 8192, "high": 12288, "xhigh": 32768, "max": 49152,
}

# Input tokens are estimated from characters, so their cost gets a wide margin.
# Output is capped exactly by max_tokens; its margin only covers a provider
# charging somewhat more than the listed price.
SAFETY_MARGIN = 1.25
OUTPUT_MARGIN = 1.1

# Models billed at a higher rate once the prompt passes a size: (input tokens,
# input multiplier, output multiplier). The catalog lists only the base price.
LONG_CONTEXT_PRICING = {"openai/gpt-6.3-astra": (272_000, 2.0, 1.5)}

# Tokens of page text assumed per web search result fed back to the model
SEARCH_RESULT_TOKENS = 2000

# Per-message framing tokens added on top of the text estimate.
MESSAGE_OVERHEAD_TOKENS = 32

# When earlier answers are pasted into later prompts, our character-based
# token estimate of that text can exceed the token count it was generated
# with (writer and reader tokenizers differ). Budget for that.
REUSED_TEXT_FACTOR = 1.5

STAGES = ("research", "research_check", "investigate", "stage1", "stage2", "stage3", "challenge", *ROUND_KINDS,
          "round_synthesis", "transcribe", "title")

# Which output cap (spending limits key prefix) each stage uses
CAP_KEY = {**{kind: "round" for kind in ROUND_KINDS}, "round_synthesis": "stage3", "research_check": "research", "investigate": "stage1",
           "challenge": "stage1", "transcribe": "stage1"}

# Calls made by the chairman, whose effort can differ from the same model's as a member
CHAIR_STAGES = ("stage3", "round_synthesis")

class CostBoundError(Exception):
    """A safe upper bound on cost cannot be established; nothing may be sent."""


class SpendingBlocked(Exception):
    """A run was refused by a spending rule."""

    def __init__(self, code: str, message: str, status: int = 402, **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra

    def detail(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


# ---------------------------------------------------------------------------
# Estimation
# ---------------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    """
    Conservative token estimate without a tokenizer.

    English averages ~4 characters per token; we assume 3. Non-ASCII text
    (CJK, emoji, accents) is counted at one token per UTF-8 byte, which no
    byte-level tokenizer can exceed: an emoji is up to 4 tokens, not 1.
    """
    if not text:
        return 0
    ascii_chars = len(text.encode("ascii", "ignore"))
    return math.ceil(ascii_chars / 3) + len(text.encode("utf-8", "surrogatepass")) - ascii_chars


def price_for(model_id: str) -> Dict[str, float]:
    """USD per 1M input/output tokens and per-request fee, or CostBoundError."""
    model = models_catalog.get_model(model_id)
    if model is None:
        raise CostBoundError(
            f"{model_id} is not in the OpenRouter price list, so its cost can't be bounded."
        )
    pricing = model["pricing"]
    if pricing.get("prompt") is None or pricing.get("completion") is None or pricing.get("request") is None:
        raise CostBoundError(
            f"{model_id} has variable pricing on OpenRouter, so its cost can't be bounded."
        )
    output = max(pricing["completion"], pricing.get("internal_reasoning") or 0.0)
    price = {"input": pricing["prompt"], "output": output, "request": pricing["request"]}
    if base_model(model_id) in LONG_CONTEXT_PRICING:
        price["long_context"] = LONG_CONTEXT_PRICING[base_model(model_id)]
    return price


def output_cap(limits: Dict[str, Any], stage: str, effort: Optional[str], model: Optional[str] = None) -> int:
    """max_tokens for a call: the stage cap plus any reasoning allowance, within the model's own maximum."""
    cap = int(limits[f"{CAP_KEY.get(stage, stage)}_max_tokens"])
    if stage != "title" and effort in REASONING_ALLOWANCE:
        cap += REASONING_ALLOWANCE[effort]
    entry = models_catalog.get_model(model) if model else None
    limit = (entry or {}).get("max_output_tokens")
    return min(cap, int(limit)) if limit else cap


def call_bound(price: Dict[str, float], input_tokens: int, max_output_tokens: int, searches: int = 0) -> float:
    """
    Upper bound in USD for one call. With web search the model may be run once
    per search plus once to answer, each time re-reading the results so far
    and able to write up to the output cap, so every such turn is counted.
    """
    turns = searches + 1
    results = SEARCH_RESULTS * SEARCH_RESULT_TOKENS
    total_in = turns * input_tokens + results * searches * (searches + 1) // 2
    total_out = turns * max_output_tokens
    rate_in, rate_out = price["input"], price["output"]
    if price.get("long_context"):
        threshold, in_x, out_x = price["long_context"]
        if input_tokens + results * searches > threshold:
            rate_in, rate_out = rate_in * in_x, rate_out * out_x
    return round(
        total_in * rate_in * SAFETY_MARGIN / 1_000_000 + total_out * rate_out * OUTPUT_MARGIN / 1_000_000
        + turns * price["request"] * SAFETY_MARGIN + searches * WEB_SEARCH_MAX_PRICE_USD, 6)


# Charged for one picture in a prompt. Providers count between a few hundred and a few thousand.
IMAGE_TOKENS = 6000


def messages_tokens(messages: List[Dict[str, Any]]) -> int:
    total = MESSAGE_OVERHEAD_TOKENS
    for m in messages:
        content = m.get("content") or ""
        if isinstance(content, list):
            total += sum(IMAGE_TOKENS if p.get("type") == "image_url" else estimate_tokens(p.get("text") or "") for p in content)
        else:
            total += estimate_tokens(content)
        # Lookups asked for, and reasoning handed back to the provider that wrote it
        total += sum(json_tokens(m[k]) for k in ("tool_calls", "reasoning_details") if m.get(k))
        total += 8 if m.get("role") == "tool" else 0
    return total


async def _require_catalog() -> Dict[str, Any]:
    catalog = await models_catalog.get_catalog()
    if not catalog["available"]:
        raise CostBoundError(
            "The OpenRouter price list could not be loaded, so a safe cost limit can't be "
            "worked out. No paid request was sent."
        )
    return catalog


class _Plan:
    """Itemised upper bound for a set of calls."""

    def __init__(self, reasoning: Dict[str, str], project_text: Optional[str] = None, extra_tokens: int = 0):
        self.limits = settings_store.get_spending_limits()
        self.reasoning = reasoning or {}
        # Project context is sent with every call except the title
        self.project_tokens = (
            estimate_tokens(with_project_context([], "stage1", project_text)[0]["content"]) + MESSAGE_OVERHEAD_TOKENS
            if project_text else 0
        ) + extra_tokens
        self.items: List[Dict[str, Any]] = []
        self.notes: List[str] = []

    def effort(self, model: str, stage: str) -> Optional[str]:
        if stage == "title":
            return None
        if stage in CHAIR_STAGES and CHAIRMAN_KEY in self.reasoning:
            return self.reasoning[CHAIRMAN_KEY]
        return self.reasoning.get(model)

    def cap(self, model: str, stage: str) -> int:
        return output_cap(self.limits, stage, self.effort(model, stage), model)

    def reused(self, stage: str) -> int:
        """
        Budgeted tokens when this stage's (not yet written) answer is pasted
        into a later prompt. Only the visible answer is pasted, never the
        hidden reasoning. Should an answer be longer still, the bound
        computed from the real prompt (RunTracker) decides whether it fits.
        """
        return math.ceil(output_cap(self.limits, stage, None) * REUSED_TEXT_FACTOR)

    def add(self, model: str, stage: str, input_tokens: int, searches: int = 0) -> None:
        price = price_for(model)
        max_out = self.cap(model, stage)
        if stage != "title":
            input_tokens += self.project_tokens
        item = {
            "model": base_model(model),
            "member": model,
            "stage": stage,
            "effort": self.effort(model, stage),
            "input_tokens": input_tokens,
            "max_output_tokens": max_out,
            "max_cost_usd": call_bound(price, input_tokens, max_out, searches),
        }
        if searches:
            item["searches"] = searches
        self.items.append(item)

    def add_investigation(self, model: str, input_tokens: int, tier: Dict[str, int]) -> float:
        """
        Money for one member's lookups: the worst case of a first step plus an
        ordinary cost for further ones. The tool loop never starts a step it
        can't pay for out of this, so the sum stays a true upper bound.
        Returns what the member may spend in all, its answer included.
        """
        from .investigate import STEP_TOKENS, TOOLS_TOKENS, TYPICAL_OUTPUT

        price, first_out = price_for(model), self.cap(model, "investigate")
        input_tokens += self.project_tokens + TOOLS_TOKENS
        amount = call_bound(price, input_tokens, first_out)
        amount += tier["extra"] * call_bound(price, input_tokens + tier["evidence"] // 2, TYPICAL_OUTPUT)
        self.items.append({
            "model": base_model(model), "member": model, "stage": "investigate", "effort": self.effort(model, "investigate"),
            "input_tokens": input_tokens, "max_output_tokens": first_out, "max_cost_usd": round(amount, 6),
        })
        self.add(model, "stage1", input_tokens - self.project_tokens + max(tier["evidence"], first_out + STEP_TOKENS))
        return round(amount + self.items[-1]["max_cost_usd"], 6)

    def add_title(self, content: str) -> bool:
        """Optional: skipped rather than unbounded."""
        try:
            self.add(TITLE_MODEL, "title", estimate_tokens(build_title_prompt(content)) + MESSAGE_OVERHEAD_TOKENS)
            return True
        except CostBoundError as e:
            self.notes.append(f"The conversation title will not be generated: {e}")
            return False

    def result(self, catalog: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
        total = round(sum(i["max_cost_usd"] for i in self.items), 6)
        by_model: Dict[str, float] = {}
        by_stage: Dict[str, float] = {}
        for i in self.items:
            by_model[i["model"]] = round(by_model.get(i["model"], 0) + i["max_cost_usd"], 6)
            by_stage[i["stage"]] = round(by_stage.get(i["stage"], 0) + i["max_cost_usd"], 6)
        reasoning_usd = 0.0
        for i in self.items:
            allowance = i["max_output_tokens"] - output_cap(self.limits, i["stage"], None)
            if allowance > 0:
                rate = price_for(i["model"])["output"]
                reasoning_usd += allowance * (i.get("searches", 0) + 1) * rate * OUTPUT_MARGIN / 1_000_000
        research_usd = sum(i["max_cost_usd"] for i in self.items if i.get("searches"))
        return {
            "total_usd": total,
            "items": self.items,
            "by_model": [{"model": m, "max_cost_usd": c} for m, c in by_model.items()],
            "by_stage": [{"stage": s, "max_cost_usd": c} for s, c in by_stage.items()],
            # Parts of the total, for display: hidden reasoning, and calls that search the web
            "reasoning_usd": round(min(reasoning_usd, total), 6),
            "research_usd": round(research_usd, 6),
            "investigation_usd": round(sum(i["max_cost_usd"] for i in self.items if i["stage"] == "investigate"), 6),
            "safety_margin": SAFETY_MARGIN,
            "notes": self.notes,
            "price_list_fetched_at": catalog.get("fetched_at"),
            **extra,
        }


def _blank_results(models: List[str], perspectives: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for m in models:
        r = {"model": m, "response": ""}
        if perspectives.get(m):
            r["perspective"] = perspectives[m]
        out.append(r)
    return out


# Tokens allowed for the evidence pack built from a research report: the
# report itself plus its source list and checks (see research.evidence_text)
EVIDENCE_OVERHEAD_TOKENS = 3000


async def estimate_run(
    content: str,
    members: List[str],
    chairman: Optional[str],
    efforts: Dict[str, str],
    include_title: bool,
    mode: str = "council",
    perspectives: Optional[Dict[str, Any]] = None,
    project_text: Optional[str] = None,
    research: Optional[Dict[str, Any]] = None,
    investigation: Optional[Dict[str, int]] = None,
    no_tools: Optional[List[str]] = None,
    challenger: Optional[str] = None,
    progress: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Upper-bound cost of a run in the given mode, itemised by model and stage.
    `research` = {"researcher", "checker", "searches", "member_searches"};
    `investigation` = a tier from investigate.TIERS if members look things up
    (except those in `no_tools`);
    `progress` = what an interrupted run already has ("report", "stage1",
    "stage2", "stage3"), which is then not paid for again.
    """
    from .research import check_messages, research_messages

    catalog = await _require_catalog()
    perspectives = perspectives or {}
    research, progress = research or {}, progress or {}
    pots: Dict[str, float] = {}
    searches = int(research.get("searches") or 0)
    plan = _Plan(efforts, project_text)

    if research.get("researcher") and not progress.get("report"):
        plan.add(research["researcher"], "research", messages_tokens(research_messages(content)), searches)
        evidence = plan.reused("research") + EVIDENCE_OVERHEAD_TOKENS
        if research.get("checker"):
            plan.add(research["checker"], "research_check",
                     messages_tokens(check_messages(content, "")) + evidence, searches)
            evidence += plan.reused("research_check")
        if mode != "research":
            plan.project_tokens += evidence  # every later call reads the evidence

    if mode != "research":
        # Stage 1: every answering model sees the question (and its own perspective)
        from .investigate import RULES
        done = {r["model"] for r in progress.get("stage1") or []}
        for model in members if not progress.get("stage1_done") else []:
            if model in done:
                continue
            tokens = messages_tokens(stage1_messages(content, perspectives.get(model), mode))
            if investigation and model not in (no_tools or []):
                pots[model] = plan.add_investigation(model, tokens + estimate_tokens(RULES) + 1000, investigation)
            else:
                plan.add(model, "stage1", tokens, int(research.get("member_searches") or 0))
        if investigation:
            plan.project_tokens += investigation["shared"] + 1500  # later calls also read what members found

    if mode in ("council", "extended", "brainstorm"):
        blank1 = _blank_results(members, perspectives)
        voting.label_responses(blank1)
        reused1 = plan.reused("stage1") * len(members)
        if mode == "brainstorm":
            template = build_brainstorm_prompt(content, blank1)
            if not progress.get("stage3"):
                plan.add(chairman, "stage3", estimate_tokens(template) + MESSAGE_OVERHEAD_TOKENS + reused1)
        else:
            # Stage 2: every member reads all answers (each at most its output cap)
            papers = voting.ballot_papers(members, blank1)
            for model in members if progress.get("stage2") is None else []:
                if papers[model]["codes"]:
                    template2 = build_ranking_prompt(content, blank1, model, papers[model])
                    plan.add(model, "stage2", estimate_tokens(template2) + MESSAGE_OVERHEAD_TOKENS + reused1)
            # Stage 3: the chairman reads all answers and all evaluations
            blank2 = [{"model": m, "ranking": ""} for m in members]
            template3 = build_chairman_prompt(content, blank1, blank2, votes=voting.tally(blank1, [], members))
            reused2 = plan.reused("stage2") * len(members) + 60 * len(members)  # and a line of the vote count each
            if not progress.get("stage3"):
                plan.add(chairman, "stage3", estimate_tokens(template3) + MESSAGE_OVERHEAD_TOKENS + reused1 + reused2)
            if challenger:
                plan.add(challenger, "challenge", estimate_tokens(build_challenge_prompt(content, blank1, ""))
                         + MESSAGE_OVERHEAD_TOKENS + reused1 + plan.reused("stage3"))

    title_enabled = plan.add_title(content) if include_title else False
    return plan.result(catalog, title_enabled=title_enabled, mode=mode, investigation_budgets=pots)


async def estimate_calls(calls: List[tuple], efforts: Dict[str, str]) -> Dict[str, Any]:
    """Upper bound for a fixed list of (model, stage, messages)."""
    catalog = await _require_catalog()
    plan = _Plan(efforts)
    for model, stage, messages in calls:
        plan.add(model, stage, messages_tokens(messages))
    return plan.result(catalog, title_enabled=False)


async def estimate_round(
    kind: str,
    content: str,
    stage1_results: List[Dict[str, Any]],
    stage2_results: List[Dict[str, Any]],
    rounds: List[Dict[str, Any]],
    previous_synthesis: str,
    chairman: str,
    reasoning: Dict[str, str],
    project_text: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Upper bound for one more round. Everything already written is known
    exactly; only this round's new outputs are budgeted at their caps.
    """
    catalog = await _require_catalog()
    plan = _Plan(reasoning, project_text)
    members = [r["model"] for r in stage1_results]
    for model in members:
        msgs = round_messages(kind, content, model, stage1_results, stage2_results, rounds, metadata)
        plan.add(model, kind, messages_tokens(msgs))
    blank_round = {"kind": kind, "responses": [{"model": m, "response": ""} for m in members]}
    template = build_chairman_prompt(content, stage1_results, stage2_results, [*rounds, blank_round], previous_synthesis)
    reused = plan.reused(kind) * len(members)
    plan.add(chairman, "round_synthesis", estimate_tokens(template) + MESSAGE_OVERHEAD_TOKENS + reused)
    return plan.result(catalog, title_enabled=False, mode="extended", round_kind=kind)


# ---------------------------------------------------------------------------
# Ledger (SQLite)
# ---------------------------------------------------------------------------

_lock = threading.RLock()
_schema_ready = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    conversation_id TEXT NOT NULL,
    config_name TEXT,
    status TEXT NOT NULL,            -- active | completed | failed | interrupted
    created_at TEXT NOT NULL,        -- UTC ISO-8601
    finished_at TEXT,
    reserved_usd REAL NOT NULL,
    estimate_json TEXT NOT NULL,
    error TEXT,
    kind TEXT,                       -- operating mode, or the kind of round
    project_id TEXT,                 -- project the question was asked in
    source TEXT                      -- owner | agent:<token id>
);
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    model TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,            -- pending | ok | rejected | unknown | blocked
    bound_usd REAL NOT NULL,         -- upper bound reserved for this call
    cost_usd REAL,                   -- actual cost when known
    cost_source TEXT,                -- provider | computed
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    reasoning_tokens INTEGER,
    effort TEXT,                     -- reasoning effort sent, if any
    searches INTEGER,                -- web searches reported (or allowed, until known)
    generation_id TEXT,
    http_status INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at);
CREATE INDEX IF NOT EXISTS runs_conversation ON runs(conversation_id);
CREATE INDEX IF NOT EXISTS calls_run ON calls(run_id);

CREATE TABLE IF NOT EXISTS agent_activity (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    agent_name TEXT,
    tool TEXT NOT NULL,
    outcome TEXT NOT NULL,           -- started | ok | refused | error
    detail TEXT,
    conversation_id TEXT,
    fingerprint TEXT,                -- identifies a repeated request
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_activity_agent ON agent_activity(agent_id, created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    global _schema_ready
    Path(SPENDING_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(SPENDING_DB_PATH, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    if not _schema_ready:
        conn.executescript(SCHEMA)
        # Columns added since the first version; older databases gain them here
        for table, column, kind in (
            ("runs", "kind", "TEXT"), ("runs", "project_id", "TEXT"), ("runs", "source", "TEXT"),
            ("calls", "effort", "TEXT"), ("calls", "searches", "INTEGER"),
        ):
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        _schema_ready = True
    return conn


@contextmanager
def connection():
    """The ledger database, for records kept next to it (assistant activity)."""
    with _lock:
        conn = _connect()
        try:
            yield conn
        finally:
            conn.close()


def _call_amount(call: sqlite3.Row) -> float:
    """What a call counts against limits."""
    if call["status"] in ("rejected", "blocked"):
        return 0.0
    if call["status"] == "ok" and call["cost_usd"] is not None:
        return call["cost_usd"]
    return call["bound_usd"]  # pending / unknown / no usage reported


def _call_category(call: sqlite3.Row, run_active: bool) -> str:
    if call["status"] in ("rejected", "blocked"):
        return "none"
    if call["status"] == "ok" and call["cost_usd"] is not None:
        return "confirmed" if call["cost_source"] == "provider" else "estimated"
    if call["status"] == "pending" and run_active:
        return "reserved"
    return "unconfirmed"


def _run_amount(run: sqlite3.Row, calls: List[sqlite3.Row]) -> float:
    spent = sum(_call_amount(c) for c in calls)
    if run["status"] == "active":
        return max(run["reserved_usd"], spent)
    return spent


def _period_starts(tz_name: str, now: Optional[datetime] = None) -> Dict[str, str]:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    to_utc = lambda d: d.astimezone(timezone.utc).isoformat(timespec="seconds")
    return {"day": to_utc(day), "week": to_utc(week), "month": to_utc(month)}


def _total_since(conn: sqlite3.Connection, since: str, where: str = "", params: tuple = ()) -> float:
    """Committed spend since a time, optionally for one project or source only."""
    total = 0.0
    for run in conn.execute(f"SELECT * FROM runs WHERE created_at >= ? {where}", (since, *params)).fetchall():
        calls = conn.execute("SELECT * FROM calls WHERE run_id = ?", (run["id"],)).fetchall()
        total += _run_amount(run, calls)
    return round(total, 6)


def _research_since(conn: sqlite3.Connection, since: str) -> float:
    """Spend on calls that could search the web, counting what running jobs still hold for them."""
    total = 0.0
    for run in conn.execute("SELECT * FROM runs WHERE created_at >= ?", (since,)).fetchall():
        calls = conn.execute(
            "SELECT * FROM calls WHERE run_id = ? AND searches IS NOT NULL", (run["id"],)).fetchall()
        spent = sum(_call_amount(c) for c in calls)
        if run["status"] == "active":
            spent = max(spent, json.loads(run["estimate_json"]).get("research_usd") or 0.0)
        total += spent
    return round(total, 6)


def _over(code: str, what: str, amount: float, spent: float, limit: float, estimate, advice: str = "") -> SpendingBlocked:
    return SpendingBlocked(
        code, f"{what}: ${spent:.2f} of ${limit:.2f} used. This run could cost up to ${amount:.2f}, which would "
              f"exceed it.{' ' + advice if advice else ''}", estimate=estimate)


def _scoped_problem(conn, starts: Dict[str, str], estimate: Dict[str, Any], limits: Dict[str, Any],
                    project_id: Optional[str], project_budget: Optional[Dict[str, Any]],
                    source: str, agent_budget: Optional[Dict[str, Any]]) -> Optional[SpendingBlocked]:
    """Budgets that apply on top of the overall limits: research, project, external assistants."""
    amount = estimate["total_usd"]
    research = estimate.get("research_usd") or 0.0
    if research:
        spent = _research_since(conn, starts["day"])
        if spent + research > limits["research_daily_limit_usd"]:
            return _over("research_limit", "Today's web research budget", research, spent,
                         limits["research_daily_limit_usd"], estimate, "Turn research off for this question, or change "
                         "the research limit in Spending.")
    for period, name in (("day", "daily"), ("month", "monthly")):
        cap = (project_budget or {}).get(f"{name}_usd")
        if project_id and cap is not None:
            spent = _total_since(conn, starts[period], "AND project_id = ?", (project_id,))
            if spent + amount > cap:
                return _over(f"project_{name}_budget", f"This project's {name} budget", amount, spent, cap, estimate)
    if source.startswith("agent:"):
        agent_budget = agent_budget or {}
        caps = {"day": ("daily", limits["autonomous_daily_usd"]), "month": ("monthly", limits["autonomous_monthly_usd"])}
        if any(cap <= 0 for _, cap in caps.values()):
            return SpendingBlocked(
                "autonomous_disabled", "Paid consultations by external assistants are off. The owner turns them on by "
                "setting a daily and a monthly allowance in the app (Spending, Edit limits).", status=403)
        if amount > (agent_budget.get("per_request_usd") or 0.0):
            return SpendingBlocked(
                "agent_request_limit", f"This consultation could cost up to ${amount:.2f}; this assistant may spend at "
                f"most ${agent_budget.get('per_request_usd') or 0.0:.2f} per consultation.", estimate=estimate)
        for period, (name, cap) in caps.items():
            spent = _total_since(conn, starts[period], "AND source LIKE 'agent:%'")
            if spent + amount > cap:
                return _over(f"autonomous_{name}_limit", f"The {name} allowance for all external assistants", amount,
                             spent, cap, estimate)
            own = agent_budget.get(f"{name}_usd") or 0.0
            spent = _total_since(conn, starts[period], "AND source = ?", (source,))
            if spent + amount > own:
                return _over(f"agent_{name}_limit", f"This assistant's {name} allowance", amount, spent, own, estimate)
        if limits["always_confirm"] or amount > limits["confirm_threshold_usd"]:
            # The owner's approval gate is not something an assistant can pass
            return SpendingBlocked(
                "owner_approval_required", f"This consultation could cost up to ${amount:.2f}, above the amount that "
                f"needs the owner's approval (${limits['confirm_threshold_usd']:.2f}). Ask the owner to run it in the "
                "app, or request something smaller.", status=403, estimate=estimate)
    return None


def preview_problem(estimate: Dict[str, Any], project_id: Optional[str] = None,
                    project_budget: Optional[Dict[str, Any]] = None, source: str = "owner",
                    agent_budget: Optional[Dict[str, Any]] = None) -> Optional[SpendingBlocked]:
    """The rule that would block this estimate right now (confirmation aside), or None. Reserves nothing."""
    limits = settings_store.get_spending_limits()
    starts = _period_starts(limits["timezone"])
    with _lock:
        conn = _connect()
        try:
            return check_limits(
                estimate["total_usd"], limits, _total_since(conn, starts["day"]), _total_since(conn, starts["month"]),
                None, estimate, check_confirmation=False,
            ) or _scoped_problem(conn, starts, estimate, limits, project_id, project_budget, source, agent_budget)
        finally:
            conn.close()


def check_limits(
    amount: float,
    limits: Dict[str, Any],
    day_spent: float,
    month_spent: float,
    approved_max_usd: Optional[float],
    estimate: Optional[Dict[str, Any]] = None,
    check_confirmation: bool = True,
    force_confirmation: bool = False,
) -> Optional[SpendingBlocked]:
    """The first spending rule a run of `amount` would break, or None."""
    if amount > limits["per_request_limit_usd"]:
        return SpendingBlocked(
            "per_request_limit",
            f"This run could cost up to ${amount:.2f}, above your per-request limit of "
            f"${limits['per_request_limit_usd']:.2f}. Nothing was changed or sent: choose a lower intelligence "
            "profile, a smaller mode or fewer models, or raise the limit in Spending.",
            estimate=estimate,
        )
    if day_spent + amount > limits["daily_limit_usd"]:
        return SpendingBlocked(
            "daily_limit",
            f"Today's spending is ${day_spent:.2f} of ${limits['daily_limit_usd']:.2f}. This run could "
            f"cost up to ${amount:.2f}, which would exceed the daily limit.",
            estimate=estimate,
        )
    if month_spent + amount > limits["monthly_limit_usd"]:
        return SpendingBlocked(
            "monthly_limit",
            f"This month's spending is ${month_spent:.2f} of ${limits['monthly_limit_usd']:.2f}. This run "
            f"could cost up to ${amount:.2f}, which would exceed the monthly limit.",
            estimate=estimate,
        )
    needs_confirmation = (
        force_confirmation or limits["always_confirm"] or amount > limits["confirm_threshold_usd"]
    )
    if check_confirmation and needs_confirmation and (
        approved_max_usd is None or approved_max_usd + 1e-9 < amount
    ):
        return SpendingBlocked(
            "confirmation_required",
            f"This run could cost up to ${amount:.2f}. Please confirm before it is sent.",
            status=409, estimate=estimate,
        )
    return None


def reserve(
    conversation_id: str,
    idempotency_key: str,
    estimate: Dict[str, Any],
    approved_max_usd: Optional[float],
    config_name: str,
    kind: str = "council",
    force_confirmation: bool = False,
    project_id: Optional[str] = None,
    project_budget: Optional[Dict[str, Any]] = None,
    source: str = "owner",
    agent_budget: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Atomically apply every spending rule and reserve the estimate.
    Returns the new run id, or raises SpendingBlocked.
    """
    limits = settings_store.get_spending_limits()
    amount = estimate["total_usd"]
    with _lock:
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id, conversation_id FROM runs WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                raise SpendingBlocked(
                    "duplicate",
                    "This question was already submitted. Open the conversation to see its result.",
                    status=409, run_id=existing["id"], conversation_id=existing["conversation_id"],
                )
            busy = conn.execute(
                "SELECT id FROM runs WHERE conversation_id = ? AND status = 'active'", (conversation_id,)
            ).fetchone()
            if busy:
                raise SpendingBlocked(
                    "conversation_busy", "The council is already working on this conversation.",
                    status=409, run_id=busy["id"],
                )
            starts = _period_starts(limits["timezone"])
            problem = check_limits(
                amount, limits, _total_since(conn, starts["day"]), _total_since(conn, starts["month"]),
                approved_max_usd, estimate, force_confirmation=force_confirmation,
                # An assistant can't confirm on the owner's behalf; its own gate is in _scoped_problem
                check_confirmation=not source.startswith("agent:"),
            ) or _scoped_problem(conn, starts, estimate, limits, project_id, project_budget, source, agent_budget)
            if problem:
                raise problem
            run_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO runs (id, idempotency_key, conversation_id, config_name, status, created_at,"
                " reserved_usd, estimate_json, kind, project_id, source)"
                " VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (run_id, idempotency_key, conversation_id, config_name, _now(), amount, json.dumps(estimate), kind,
                 project_id, source),
            )
            conn.execute("COMMIT")
            return run_id
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def finish_run(run_id: str, status: str, error: Optional[str] = None) -> None:
    with _lock:
        conn = _connect()
        try:
            # Any call still pending at this point has an unknown outcome
            conn.execute(
                "UPDATE calls SET status = 'unknown', finished_at = ?, error = COALESCE(error, 'interrupted')"
                " WHERE run_id = ? AND status = 'pending'", (_now(), run_id),
            )
            conn.execute(
                "UPDATE runs SET status = ?, finished_at = ?, error = ? WHERE id = ?",
                (status, _now(), error, run_id),
            )
        finally:
            conn.close()


def recover_interrupted() -> int:
    """
    After a restart, runs that were active cannot still be running. Mark them
    interrupted; their in-flight calls stay counted at their upper bound.
    """
    with _lock:
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE calls SET status = 'unknown', finished_at = ?, error = 'server restarted mid-call'"
                " WHERE status = 'pending'", (_now(),),
            )
            n = conn.execute(
                "UPDATE runs SET status = 'interrupted', finished_at = ?, error = 'server restarted'"
                " WHERE status = 'active'", (_now(),),
            ).rowcount
            conn.execute("COMMIT")
            return n
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Per-run tracking of paid calls
# ---------------------------------------------------------------------------

class PaidCall:
    def __init__(self, call_id: str, bound: float, price: Dict[str, float], max_tokens: int):
        self.id = call_id
        self.bound = bound
        self.price = price
        self.max_tokens = max_tokens


class RunTracker:
    """Gatekeeper for every paid call in one council run."""

    def __init__(self, run_id: str, reserved_usd: float, reasoning: Dict[str, str]):
        self.run_id = run_id
        self.remaining = reserved_usd
        self.reasoning = reasoning or {}
        self.limits = settings_store.get_spending_limits()
        self._lock = threading.Lock()
        self.refused: List[Dict[str, str]] = []

    def quote(self, model: str, stage: str, messages: List[Dict[str, Any]], effort: Optional[str], extra_tokens: int = 0) -> Dict[str, Any]:
        """Worst case of a possible call, project context included. Reserves nothing."""
        max_tokens = output_cap(self.limits, stage, effort or self.reasoning.get(model), base_model(model))
        tokens = messages_tokens(with_project_context(messages, stage)) + extra_tokens
        return {"usd": call_bound(price_for(model), tokens, max_tokens), "max_tokens": max_tokens, "input_tokens": tokens}

    def begin_call(self, model: str, stage: str, messages: List[Dict[str, Any]],
                   effort: Optional[str] = None, searches: int = 0, extra_tokens: int = 0) -> Optional[PaidCall]:
        """Reserve budget for a call. Returns None (and records why) if it must not be sent."""
        member, model = model, base_model(model)
        try:
            price = price_for(model)
        except CostBoundError as e:
            self._record_blocked(model, stage, str(e))
            return None
        effort = effort or self.reasoning.get(member)
        max_tokens = output_cap(self.limits, stage, effort, model)
        bound = call_bound(price, messages_tokens(messages) + extra_tokens, max_tokens, searches)
        with self._lock:
            if bound > self.remaining + 1e-9:
                reason = (f"Skipped: could cost up to ${bound:.4f}, more than the ${self.remaining:.4f} "
                          "left in this run's reservation.")
                self._record_blocked(model, stage, reason)
                return None
            self.remaining -= bound
        call_id = str(uuid.uuid4())
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO calls (id, run_id, model, stage, status, bound_usd, created_at, effort, searches)"
                    " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                    (call_id, self.run_id, model, stage, bound, _now(), effort, searches or None),
                )
            finally:
                conn.close()
        return PaidCall(call_id, bound, price, max_tokens)

    def _record_blocked(self, model: str, stage: str, reason: str) -> None:
        self.refused.append({"model": model, "stage": stage, "reason": reason})
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO calls (id, run_id, model, stage, status, bound_usd, error, created_at, finished_at)"
                    " VALUES (?, ?, ?, ?, 'blocked', 0, ?, ?, ?)",
                    (str(uuid.uuid4()), self.run_id, model, stage, reason, _now(), _now()),
                )
            finally:
                conn.close()

    def finish_call(
        self,
        call: PaidCall,
        status: str,
        usage: Optional[Dict[str, Any]] = None,
        http_status: Optional[int] = None,
        error: Optional[str] = None,
        generation_id: Optional[str] = None,
    ) -> float:
        """
        Record the outcome and return what it counts against the reservation. status: 'ok' (response received), 'rejected'
        (provider refused before generating; not billed) or 'unknown'.
        """
        cost = source = None
        prompt_tokens = completion_tokens = reasoning_tokens = searches = None
        if usage:
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            found = (usage.get("server_tool_use") or {}).get("web_search_requests")
            searches = found if isinstance(found, int) else None
            if isinstance(usage.get("cost"), (int, float)):
                cost, source = float(usage["cost"]), "provider"
            elif isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
                cost = (prompt_tokens * call.price["input"] + completion_tokens * call.price["output"]) / 1_000_000
                cost += (searches or 0) * WEB_SEARCH_MAX_PRICE_USD
                cost, source = round(cost + call.price["request"], 8), "computed"

        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE calls SET status = ?, cost_usd = ?, cost_source = ?, prompt_tokens = ?,"
                    " completion_tokens = ?, reasoning_tokens = ?, generation_id = ?, http_status = ?,"
                    " error = ?, finished_at = ?, searches = COALESCE(?, searches) WHERE id = ?",
                    (status, cost, source, prompt_tokens, completion_tokens, reasoning_tokens,
                     generation_id, http_status, error, _now(), searches, call.id),
                )
            finally:
                conn.close()

        # Return unused budget so later stages can use it. A call that cost
        # more than its bound uses up the excess too, so the run as a whole
        # stays within its reservation (later calls are refused instead).
        if status == "rejected":
            counted = 0.0
        elif status == "ok" and cost is not None:
            counted = cost
        else:
            counted = call.bound
        with self._lock:
            self.remaining += call.bound - counted
        return counted


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _load_runs(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> List[Dict[str, Any]]:
    runs = conn.execute(f"SELECT * FROM runs {where} ORDER BY created_at DESC, rowid DESC", params).fetchall()
    out = []
    for run in runs:
        calls = conn.execute("SELECT * FROM calls WHERE run_id = ? ORDER BY created_at", (run["id"],)).fetchall()
        out.append({"run": run, "calls": calls})
    return out


def _empty_totals() -> Dict[str, float]:
    return {"confirmed": 0.0, "estimated": 0.0, "unconfirmed": 0.0, "reserved": 0.0, "total": 0.0}


def _add_run(totals: Dict[str, float], run: sqlite3.Row, calls: List[sqlite3.Row]) -> None:
    active = run["status"] == "active"
    counted_calls = 0.0
    for c in calls:
        cat = _call_category(c, active)
        if cat == "none":
            continue
        amt = _call_amount(c)
        totals[cat] += amt
        counted_calls += amt
    if active:
        # Budget reserved for calls that have not started yet
        totals["reserved"] += max(0.0, run["reserved_usd"] - counted_calls)
    totals["total"] += _run_amount(run, calls)


def _round(d: Dict[str, float]) -> Dict[str, float]:
    return {k: round(v, 6) for k, v in d.items()}


def run_summary(run: sqlite3.Row, calls: List[sqlite3.Row]) -> Dict[str, Any]:
    totals = _empty_totals()
    _add_run(totals, run, calls)
    active = run["status"] == "active"
    by_model: Dict[str, Dict[str, float]] = {}
    by_stage: Dict[str, Dict[str, float]] = {}
    for c in calls:
        cat = _call_category(c, active)
        if cat == "none":
            continue
        for key, bucket in ((c["model"], by_model), (c["stage"], by_stage)):
            entry = bucket.setdefault(key, _empty_totals())
            entry[cat] += _call_amount(c)
            entry["total"] += _call_amount(c)
    return {
        "run_id": run["id"],
        "conversation_id": run["conversation_id"],
        "config_name": run["config_name"],
        "kind": run["kind"] or "council",
        "project_id": run["project_id"],
        "source": run["source"] or "owner",
        "status": run["status"],
        "created_at": run["created_at"],
        "finished_at": run["finished_at"],
        "reserved_usd": run["reserved_usd"],
        "totals": _round(totals),
        "by_model": [{"model": k, **_round(v)} for k, v in by_model.items()],
        "by_stage": [{"stage": k, **_round(v)} for k, v in by_stage.items()],
        "calls": [{
            "model": c["model"], "stage": c["stage"], "status": c["status"],
            "category": _call_category(c, active),
            "amount_usd": round(_call_amount(c), 6), "bound_usd": c["bound_usd"],
            "cost_usd": c["cost_usd"], "cost_source": c["cost_source"],
            "prompt_tokens": c["prompt_tokens"], "completion_tokens": c["completion_tokens"],
            "reasoning_tokens": c["reasoning_tokens"], "error": c["error"],
            "effort": c["effort"], "searches": c["searches"],
        } for c in calls],
    }


def runs_for_conversation(conversation_id: str) -> List[Dict[str, Any]]:
    with _lock:
        conn = _connect()
        try:
            rows = _load_runs(conn, "WHERE conversation_id = ?", (conversation_id,))
        finally:
            conn.close()
    return [run_summary(r["run"], r["calls"]) for r in reversed(rows)]


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = _connect()
        try:
            rows = _load_runs(conn, "WHERE id = ?", (run_id,))
        finally:
            conn.close()
    return run_summary(rows[0]["run"], rows[0]["calls"]) if rows else None


def spent_by(where: str, params: tuple) -> Dict[str, float]:
    """Today's and this month's committed spend for the runs matching a condition."""
    starts = _period_starts(settings_store.get_spending_limits()["timezone"])
    with _lock:
        conn = _connect()
        try:
            return {p: _total_since(conn, starts[p], where, params) for p in ("day", "month")}
        finally:
            conn.close()


def project_spend(project_id: str) -> Dict[str, float]:
    return spent_by("AND project_id = ?", (project_id,))


def agent_spend(agent_id: str) -> Dict[str, float]:
    return spent_by("AND source = ?", (f"agent:{agent_id}",))


def summary(titles: Optional[Dict[str, str]] = None, breakdown_period: str = "month") -> Dict[str, Any]:
    """Dashboard data: period totals, limit status and breakdowns."""
    limits = settings_store.get_spending_limits()
    starts = _period_starts(limits["timezone"])
    with _lock:
        conn = _connect()
        try:
            rows = _load_runs(conn)
        finally:
            conn.close()

    periods = {p: _empty_totals() for p in ("day", "week", "month", "lifetime")}
    by_model: Dict[str, Dict[str, float]] = {}
    by_stage: Dict[str, Dict[str, float]] = {}
    by_conversation: Dict[str, Dict[str, Any]] = {}
    by_project: Dict[str, Dict[str, float]] = {}
    by_source: Dict[str, Dict[str, float]] = {}
    failed: Dict[str, Any] = {"calls": 0, "counted_usd": 0.0}
    since = starts.get(breakdown_period, "")  # lifetime -> ""

    for r in rows:
        run, calls = r["run"], r["calls"]
        _add_run(periods["lifetime"], run, calls)
        for p in ("day", "week", "month"):
            if run["created_at"] >= starts[p]:
                _add_run(periods[p], run, calls)

        conv = by_conversation.setdefault(run["conversation_id"], {
            "conversation_id": run["conversation_id"],
            "title": (titles or {}).get(run["conversation_id"]),
            "runs": 0, "last_run_at": run["created_at"], **_empty_totals(),
        })
        conv["runs"] += 1
        _add_run(conv, run, calls)

        if run["created_at"] >= since:
            active = run["status"] == "active"
            if run["project_id"]:
                _add_run(by_project.setdefault(run["project_id"], _empty_totals()), run, calls)
            _add_run(by_source.setdefault(run["source"] or "owner", _empty_totals()), run, calls)
            for c in calls:
                cat = _call_category(c, active)
                if c["status"] in ("unknown", "rejected") or (c["status"] == "ok" and c["error"]):
                    failed["calls"] += 1
                    failed["counted_usd"] = round(failed["counted_usd"] + _call_amount(c), 6)
                if cat == "none":
                    continue
                for key, bucket in ((c["model"], by_model), (c["stage"], by_stage)):
                    entry = bucket.setdefault(key, _empty_totals())
                    entry[cat] += _call_amount(c)
                    entry["total"] += _call_amount(c)

    day_total = periods["day"]["total"]
    month_total = periods["month"]["total"]
    return {
        "limits": limits,
        "period_starts": starts,
        "periods": {k: _round(v) for k, v in periods.items()},
        "remaining": {
            "day": round(max(0.0, limits["daily_limit_usd"] - day_total), 6),
            "month": round(max(0.0, limits["monthly_limit_usd"] - month_total), 6),
        },
        "breakdown_period": breakdown_period,
        "by_model": sorted(
            [{"model": k, **_round(v)} for k, v in by_model.items()], key=lambda x: -x["total"]
        ),
        "by_stage": [{"stage": k, **_round(v)} for k, v in sorted(by_stage.items(), key=lambda kv: STAGES.index(kv[0]) if kv[0] in STAGES else 99)],
        "by_project": sorted(
            [{"project_id": k, **_round(v)} for k, v in by_project.items()], key=lambda x: -x["total"]),
        "by_source": sorted(
            [{"source": k, **_round(v)} for k, v in by_source.items()], key=lambda x: -x["total"]),
        # Calls that failed or returned nothing usable, and what they still count
        "failed": failed,
        "by_conversation": sorted(
            [{**{k: (round(v, 6) if isinstance(v, float) else v) for k, v in c.items()}} for c in by_conversation.values()],
            key=lambda x: x["last_run_at"], reverse=True,
        )[:100],
        "recent_runs": [run_summary(r["run"], r["calls"]) for r in rows[:20]],
    }


def limit_status() -> Dict[str, Any]:
    """Today's and this month's committed spend versus the limits."""
    limits = settings_store.get_spending_limits()
    starts = _period_starts(limits["timezone"])
    with _lock:
        conn = _connect()
        try:
            day = _total_since(conn, starts["day"])
            month = _total_since(conn, starts["month"])
            research = _research_since(conn, starts["day"])
            agents = {p: _total_since(conn, starts[p], "AND source LIKE 'agent:%'") for p in ("day", "month")}
        finally:
            conn.close()
    return {
        "research_day_spent_usd": research, "research_daily_limit_usd": limits["research_daily_limit_usd"],
        "autonomous_day_spent_usd": agents["day"], "autonomous_daily_usd": limits["autonomous_daily_usd"],
        "autonomous_month_spent_usd": agents["month"], "autonomous_monthly_usd": limits["autonomous_monthly_usd"],
        "day_spent_usd": day, "daily_limit_usd": limits["daily_limit_usd"],
        "month_spent_usd": month, "monthly_limit_usd": limits["monthly_limit_usd"],
        "per_request_limit_usd": limits["per_request_limit_usd"],
        "confirm_threshold_usd": limits["confirm_threshold_usd"],
        "always_confirm": limits["always_confirm"],
    }


# ---------------------------------------------------------------------------
# OpenRouter balance (read-only)
# ---------------------------------------------------------------------------

_balance_cache: Dict[str, Any] = {"value": None, "at": 0.0}
_balance_lock = asyncio.Lock()
BALANCE_TTL = 60


async def get_balance(force: bool = False) -> Dict[str, Any]:
    """
    Remaining OpenRouter credit, when the API reports it. Uses two read-only
    endpoints: account credits and the current key's spending limit.
    """
    async with _balance_lock:
        if not force and _balance_cache["value"] and time.time() - _balance_cache["at"] < BALANCE_TTL:
            return _balance_cache["value"]
        result: Dict[str, Any] = {
            "available": False, "credits_remaining_usd": None, "total_credits_usd": None,
            "key_limit_remaining_usd": None, "key_limit_usd": None, "error": None,
            "checked_at": _now(),
        }
        if not OPENROUTER_API_KEY:
            result["error"] = "OPENROUTER_API_KEY is not set"
        else:
            headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}"}
            errors = []
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    try:
                        r = await client.get(OPENROUTER_CREDITS_URL, headers=headers)
                        r.raise_for_status()
                        data = r.json().get("data") or {}
                        total, used = data.get("total_credits"), data.get("total_usage")
                        if isinstance(total, (int, float)) and isinstance(used, (int, float)):
                            result["total_credits_usd"] = round(total, 6)
                            result["credits_remaining_usd"] = round(total - used, 6)
                    except Exception as e:
                        errors.append(f"credits: {type(e).__name__}")
                    try:
                        r = await client.get(OPENROUTER_KEY_URL, headers=headers)
                        r.raise_for_status()
                        data = r.json().get("data") or {}
                        if isinstance(data.get("limit_remaining"), (int, float)):
                            result["key_limit_remaining_usd"] = round(data["limit_remaining"], 6)
                        if isinstance(data.get("limit"), (int, float)):
                            result["key_limit_usd"] = round(data["limit"], 6)
                    except Exception as e:
                        errors.append(f"key: {type(e).__name__}")
            except Exception as e:
                errors.append(type(e).__name__)
            result["available"] = (
                result["credits_remaining_usd"] is not None or result["key_limit_remaining_usd"] is not None
            )
            if errors and not result["available"]:
                result["error"] = "OpenRouter balance unavailable (" + ", ".join(errors) + ")"
        _balance_cache.update(value=result, at=time.time())
        return result
