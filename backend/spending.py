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
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from . import models_catalog, settings_store
from .config import (
    OPENROUTER_API_KEY,
    OPENROUTER_CREDITS_URL,
    OPENROUTER_KEY_URL,
    SPENDING_DB_PATH,
    TITLE_MODEL,
)
from .council import (
    build_chairman_prompt, build_ranking_prompt, build_title_prompt, round_messages, stage1_messages,
)
from .run_context import current_run, with_project_context  # noqa: F401  (current_run re-exported for callers)

# Extra output tokens allowed when a reasoning effort is set for a model.
# Reasoning tokens are billed as output and count against max_tokens.
REASONING_ALLOWANCE = {"low": 2048, "medium": 8192, "high": 16384}

# Multiplier applied to every bound to absorb token-count estimation error.
SAFETY_MARGIN = 1.25

# Per-message framing tokens added on top of the text estimate.
MESSAGE_OVERHEAD_TOKENS = 32

# When earlier answers are pasted into later prompts, our character-based
# token estimate of that text can exceed the token count it was generated
# with (writer and reader tokenizers differ). Budget for that.
REUSED_TEXT_FACTOR = 1.5

STAGES = ("stage1", "stage2", "stage3", "rebuttal", "reconsideration", "round_synthesis", "title")

# Which output cap (spending limits key prefix) each stage uses
CAP_KEY = {"rebuttal": "round", "reconsideration": "round", "round_synthesis": "stage3"}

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
    ascii_chars = non_ascii_bytes = 0
    for ch in text:
        code = ord(ch)
        if code < 128:
            ascii_chars += 1
        else:
            non_ascii_bytes += 2 if code < 0x800 else 3 if code < 0x10000 else 4
    return math.ceil(ascii_chars / 3) + non_ascii_bytes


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
    return {"input": pricing["prompt"], "output": output, "request": pricing["request"]}


def output_cap(limits: Dict[str, Any], stage: str, effort: Optional[str]) -> int:
    """max_tokens for a call: the stage cap plus any reasoning allowance."""
    cap = int(limits[f"{CAP_KEY.get(stage, stage)}_max_tokens"])
    if stage != "title" and effort in REASONING_ALLOWANCE:
        cap += REASONING_ALLOWANCE[effort]
    return cap


def call_bound(price: Dict[str, float], input_tokens: int, max_output_tokens: int) -> float:
    raw = (input_tokens * price["input"] + max_output_tokens * price["output"]) / 1_000_000
    return round((raw + price["request"]) * SAFETY_MARGIN, 6)


def messages_tokens(messages: List[Dict[str, str]]) -> int:
    return sum(estimate_tokens(m.get("content") or "") for m in messages) + MESSAGE_OVERHEAD_TOKENS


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

    def __init__(self, reasoning: Dict[str, str], project_text: Optional[str] = None):
        self.limits = settings_store.get_spending_limits()
        self.reasoning = reasoning or {}
        # Project context is sent with every call except the title
        self.project_tokens = (
            estimate_tokens(with_project_context([], "stage1", project_text)[0]["content"]) + MESSAGE_OVERHEAD_TOKENS
            if project_text else 0
        )
        self.items: List[Dict[str, Any]] = []
        self.notes: List[str] = []

    def cap(self, model: str, stage: str) -> int:
        return output_cap(self.limits, stage, None if stage == "title" else self.reasoning.get(model))

    def reused(self, model: str, stage: str) -> int:
        """Budgeted tokens when this call's (not yet written) output is pasted into a later prompt."""
        return math.ceil(self.cap(model, stage) * REUSED_TEXT_FACTOR)

    def add(self, model: str, stage: str, input_tokens: int) -> None:
        price = price_for(model)
        max_out = self.cap(model, stage)
        if stage != "title":
            input_tokens += self.project_tokens
        self.items.append({
            "model": model,
            "stage": stage,
            "input_tokens": input_tokens,
            "max_output_tokens": max_out,
            "max_cost_usd": call_bound(price, input_tokens, max_out),
        })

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
        return {
            "total_usd": total,
            "items": self.items,
            "by_model": [{"model": m, "max_cost_usd": c} for m, c in by_model.items()],
            "by_stage": [{"stage": s, "max_cost_usd": c} for s, c in by_stage.items()],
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


async def estimate_run(
    content: str,
    config: Dict[str, Any],
    include_title: bool,
    mode: str = "council",
    single_model: Optional[str] = None,
    perspectives: Optional[Dict[str, Any]] = None,
    project_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Upper-bound cost of a run in the given mode, itemised by model and stage."""
    catalog = await _require_catalog()
    perspectives = perspectives or {}
    plan = _Plan(config.get("reasoning") or {}, project_text)
    members = [single_model] if mode == "single" else list(config["council_models"])
    chairman = config["chairman_model"]

    # Stage 1: every answering model sees the question (and its own perspective)
    for model in members:
        plan.add(model, "stage1", messages_tokens(stage1_messages(content, perspectives.get(model))))

    if mode in ("council", "extended"):
        blank1 = _blank_results(members, perspectives)
        reused1 = sum(plan.reused(m, "stage1") for m in members)
        # Stage 2: every member reads all answers (each at most its output cap)
        template2, _ = build_ranking_prompt(content, blank1)
        stage2_in = estimate_tokens(template2) + MESSAGE_OVERHEAD_TOKENS + reused1
        for model in members:
            plan.add(model, "stage2", stage2_in)
        # Stage 3: the chairman reads all answers and all evaluations
        blank2 = [{"model": m, "ranking": ""} for m in members]
        template3 = build_chairman_prompt(content, blank1, blank2)
        reused2 = sum(plan.reused(m, "stage2") for m in members)
        plan.add(chairman, "stage3", estimate_tokens(template3) + MESSAGE_OVERHEAD_TOKENS + reused1 + reused2)

    title_enabled = plan.add_title(content) if include_title else False
    return plan.result(catalog, title_enabled=title_enabled, mode=mode)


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
) -> Dict[str, Any]:
    """
    Upper bound for one extended-council round. Everything already written
    is known exactly; only this round's new outputs are budgeted at their caps.
    """
    catalog = await _require_catalog()
    plan = _Plan(reasoning, project_text)
    members = [r["model"] for r in stage1_results]
    for model in members:
        msgs = round_messages(kind, content, model, stage1_results, stage2_results, rounds)
        plan.add(model, kind, messages_tokens(msgs))
    blank_round = {"kind": kind, "responses": [{"model": m, "response": ""} for m in members]}
    template = build_chairman_prompt(content, stage1_results, stage2_results, [*rounds, blank_round], previous_synthesis)
    reused = sum(plan.reused(m, kind) for m in members)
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
    kind TEXT                        -- single | comparison | council | extended | rebuttal | reconsideration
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
    generation_id TEXT,
    http_status INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at);
CREATE INDEX IF NOT EXISTS runs_conversation ON runs(conversation_id);
CREATE INDEX IF NOT EXISTS calls_run ON calls(run_id);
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
        # Databases created before modes existed lack runs.kind
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
        if "kind" not in columns:
            conn.execute("ALTER TABLE runs ADD COLUMN kind TEXT")
        _schema_ready = True
    return conn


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


def _total_since(conn: sqlite3.Connection, since: str) -> float:
    total = 0.0
    for run in conn.execute("SELECT * FROM runs WHERE created_at >= ?", (since,)).fetchall():
        calls = conn.execute("SELECT * FROM calls WHERE run_id = ?", (run["id"],)).fetchall()
        total += _run_amount(run, calls)
    return round(total, 6)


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
            f"${limits['per_request_limit_usd']:.2f}. Lower the output caps, or use fewer or cheaper models.",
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
            )
            if problem:
                raise problem
            run_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO runs (id, idempotency_key, conversation_id, config_name, status, created_at,"
                " reserved_usd, estimate_json, kind) VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (run_id, idempotency_key, conversation_id, config_name, _now(), amount, json.dumps(estimate), kind),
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

    def begin_call(self, model: str, stage: str, messages: List[Dict[str, str]]) -> Optional[PaidCall]:
        """Reserve budget for a call. Returns None (and records why) if it must not be sent."""
        try:
            price = price_for(model)
        except CostBoundError as e:
            self._record_blocked(model, stage, str(e))
            return None
        max_tokens = output_cap(self.limits, stage, self.reasoning.get(model))
        bound = call_bound(price, messages_tokens(messages), max_tokens)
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
                    "INSERT INTO calls (id, run_id, model, stage, status, bound_usd, created_at)"
                    " VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                    (call_id, self.run_id, model, stage, bound, _now()),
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
    ) -> None:
        """
        Record the outcome. status: 'ok' (response received), 'rejected'
        (provider refused before generating; not billed) or 'unknown'.
        """
        cost = source = None
        prompt_tokens = completion_tokens = reasoning_tokens = None
        if usage:
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            if isinstance(usage.get("cost"), (int, float)):
                cost, source = float(usage["cost"]), "provider"
            elif isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
                cost = (prompt_tokens * call.price["input"] + completion_tokens * call.price["output"]) / 1_000_000
                cost, source = round(cost + call.price["request"], 8), "computed"

        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE calls SET status = ?, cost_usd = ?, cost_source = ?, prompt_tokens = ?,"
                    " completion_tokens = ?, reasoning_tokens = ?, generation_id = ?, http_status = ?,"
                    " error = ?, finished_at = ? WHERE id = ?",
                    (status, cost, source, prompt_tokens, completion_tokens, reasoning_tokens,
                     generation_id, http_status, error, _now(), call.id),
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


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _load_runs(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> List[Dict[str, Any]]:
    runs = conn.execute(f"SELECT * FROM runs {where} ORDER BY created_at DESC", params).fetchall()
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
            for c in calls:
                cat = _call_category(c, active)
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
        finally:
            conn.close()
    return {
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
