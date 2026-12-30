"""Spending controls: limits, reservations, the ledger, and the gate every paid call passes.

How a run is paid for:

1. ``estimates.py`` works out what the run needs, could use and usually costs.
   If any price is unknown, nothing is run.
2. ``reserve`` atomically checks every limit that applies (one assignment, day,
   month, project, research, external assistants), counting what other runs
   still hold, and records the reservation: the approved maximum. It runs
   inside a SQLite ``BEGIN IMMEDIATE`` transaction behind a process lock, so
   concurrent submissions cannot both squeeze under a limit.
3. During the run, ``RunTracker`` is consulted before every paid call: it
   computes the call's worst case from the real prompt and refuses the call if
   what is left of the approved maximum cannot cover it. Money a step didn't
   need is available to the steps after it, and in the end nobody's.
4. After each call the provider-reported cost (``usage.cost``) is stored.
   Calls whose outcome is unknown (timeouts, server errors, interruptions)
   stay counted at their worst case until ``reconcile`` can settle them.

An assignment is a question with everything later paid for because of it:
rounds, finishing an interrupted run, further investigation. The limit for one
assignment covers all of it, so splitting work up doesn't get around the limit.

Nothing here can buy credits: the only OpenRouter account endpoints used are
read-only lookups.
"""

import asyncio
import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
import statistics
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from . import models_catalog, settings_store
from .config import (
    OPENROUTER_API_KEY, OPENROUTER_CREDITS_URL, OPENROUTER_GENERATION_URL, OPENROUTER_KEY_URL, SPENDING_DB_PATH,
    WEB_SEARCH_MAX_PRICE_USD, base_model,
)
from .estimates import (  # noqa: F401  (re-exported: callers and tests reach them here)
    GROUP, SAFETY_MARGIN, STAGES, CostBoundError, affordable_output, call_bound, estimate_calls, estimate_round,
    estimate_run, estimate_tokens, group_of, groups_of, messages_tokens, output_cap, output_room, price_for, rates, required,
)
from .resources import EXCEPTION_CEILING_USD
from .run_context import current_pot, with_project_context


class SpendingBlocked(Exception):
    """A run was refused by a spending rule. `rule` names a limit that stood in the way, and what is used of it."""

    def __init__(self, code: str, message: str, status: int = 402, rule: str = "", **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.rule = rule
        self.extra = extra

    def detail(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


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
    source TEXT,                     -- owner | agent:<token id>
    assignment_id TEXT,              -- the first run of the assignment this belongs to
    exception_usd REAL               -- the owner's one-time approval, if it went above the limits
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
    max_tokens INTEGER,              -- most output it was allowed
    searches INTEGER,                -- web searches reported (or allowed, until known); NULL: could not search
    cached_tokens INTEGER,           -- part of the prompt re-read from the provider's cache
    served_model TEXT,               -- the model that answered, as reported
    provider TEXT,                   -- the company that ran it
    generation_id TEXT,
    http_status INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    key_tag TEXT                     -- which API key paid (part of a hash)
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
            ("runs", "assignment_id", "TEXT"), ("runs", "exception_usd", "REAL"),
            ("calls", "effort", "TEXT"), ("calls", "searches", "INTEGER"), ("calls", "max_tokens", "INTEGER"),
            ("calls", "cached_tokens", "INTEGER"), ("calls", "served_model", "TEXT"), ("calls", "provider", "TEXT"),
            ("calls", "key_tag", "TEXT"),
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


# What a call counts against limits: nothing if it was never billed, its cost once known, else its worst case
_CALL_AMOUNT = ("CASE WHEN status IN ('rejected', 'blocked') THEN 0 WHEN status = 'ok' AND cost_usd IS NOT NULL THEN cost_usd"
                " ELSE bound_usd END")
# A run still going holds its whole reservation
_RUN_AMOUNT = (f"MAX(CASE WHEN status = 'active' THEN reserved_usd ELSE 0 END,"
               f" (SELECT COALESCE(SUM({_CALL_AMOUNT}), 0) FROM calls WHERE run_id = runs.id))")


def _call_amount(call: sqlite3.Row) -> float:
    """The same rule as _CALL_AMOUNT, for a loaded row."""
    if call["status"] in ("rejected", "blocked"):
        return 0.0
    if call["status"] == "ok" and call["cost_usd"] is not None:
        return call["cost_usd"]
    return call["bound_usd"]  # pending / unknown / no usage reported


# Finished, but its real cost isn't known
_OPEN = "bound_usd > 0 AND (calls.status = 'unknown' OR (calls.status = 'ok' AND cost_usd IS NULL))"


def _open(call: sqlite3.Row) -> bool:
    """The same rule as _OPEN, for a loaded row."""
    return call["bound_usd"] > 0 and (call["status"] == "unknown" or (call["status"] == "ok" and call["cost_usd"] is None))


def _key_tag() -> Optional[str]:
    """Tells API keys apart without storing them."""
    return hashlib.sha256(OPENROUTER_API_KEY.encode()).hexdigest()[:12] if OPENROUTER_API_KEY else None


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


def _total(conn: sqlite3.Connection, where: str, params: tuple) -> float:
    return round(conn.execute(f"SELECT COALESCE(SUM({_RUN_AMOUNT}), 0) FROM runs WHERE {where}", params).fetchone()[0], 6)


def _total_since(conn: sqlite3.Connection, since: str, where: str = "", params: tuple = ()) -> float:
    """Committed spend since a time, optionally for one project or source only."""
    return _total(conn, f"created_at >= ? {where}", (since, *params))


ASSIGNMENT_RUNS = "COALESCE(assignment_id, id) = ?"


def _assignment_total(conn: sqlite3.Connection, assignment_id: Optional[str]) -> float:
    """What an assignment has taken so far: the first run and everything paid for because of it."""
    if not assignment_id:
        return 0.0
    return _total(conn, ASSIGNMENT_RUNS, (assignment_id,))


def assignment_spend(assignment_id: Optional[str]) -> float:
    """What an assignment has taken so far."""
    if not assignment_id:
        return 0.0
    with connection() as conn:
        return _assignment_total(conn, assignment_id)


def _research_since(conn: sqlite3.Connection, since: str) -> float:
    """Spend on calls that could search the web, counting what running jobs still hold for them."""
    total = 0.0
    for run in conn.execute("SELECT id, status, estimate_json FROM runs WHERE created_at >= ?", (since,)).fetchall():
        spent = conn.execute(f"SELECT COALESCE(SUM({_CALL_AMOUNT}), 0) FROM calls WHERE run_id = ? AND searches IS NOT NULL",
                             (run["id"],)).fetchone()[0]
        if run["status"] == "active":
            spent = max(spent, json.loads(run["estimate_json"]).get("research_usd") or 0.0)
        total += spent
    return round(total, 6)


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

def _limits_for(conn: sqlite3.Connection, limits: Dict[str, Any], project_id: Optional[str], project_budget: Optional[Dict[str, Any]],
                source: str, agent_budget: Optional[Dict[str, Any]], assignment_id: Optional[str]) -> List[Dict[str, Any]]:
    """Every limit that applies to a run right now, in the order in which they are explained."""
    starts = _period_starts(limits["timezone"])
    found: List[Dict[str, Any]] = []
    done = (ASSIGNMENT_RUNS, (assignment_id or "",))  # the runs a limit counts: SQL condition and its values
    since = lambda period, where="", *params: (f"created_at >= ? {where}", (starts[period], *params))

    def add(code: str, what: str, limit: float, runs: tuple, **extra: Any) -> None:
        spent = _total(conn, *runs)
        found.append({"code": code, "what": what, "limit_usd": limit, "spent_usd": spent, "left_usd": round(limit - spent, 6), "runs": runs, **extra})

    add("per_request_limit", "The limit for one assignment", limits["per_request_limit_usd"], done)
    add("daily_limit", "Today's spending", limits["daily_limit_usd"], since("day"))
    add("monthly_limit", "This month's spending", limits["monthly_limit_usd"], since("month"))
    for period, name in (("day", "daily"), ("month", "monthly")):
        cap = (project_budget or {}).get(f"{name}_usd")
        if project_id and cap is not None:
            add(f"project_{name}_budget", f"This project's {name} budget", cap, since(period, "AND project_id = ?", project_id))
    if source.startswith("agent:"):
        own = agent_budget or {}
        agents = "AND source LIKE 'agent:%'"
        add("autonomous_assignment_limit", "The allowance for one assignment by an external assistant",
            limits["autonomous_per_assignment_usd"], done, status=402)
        if limits["autonomous_daily_usd"] is not None:
            add("autonomous_daily_limit", "The daily allowance for all external assistants", limits["autonomous_daily_usd"], since("day", agents))
        add("autonomous_monthly_limit", "The monthly allowance for all external assistants", limits["autonomous_monthly_usd"], since("month", agents))
        add("agent_request_limit", "This assistant's limit for one consultation", own.get("per_request_usd") or 0.0, done)
        for period, name in (("day", "daily"), ("month", "monthly")):
            add(f"agent_{name}_limit", f"This assistant's {name} allowance", own.get(f"{name}_usd") or 0.0, since(period, "AND source = ?", source))
        # The owner's approval gate is not something an assistant can pass
        add("owner_approval_required", "The amount above which the owner must approve",
            0.0 if limits["always_confirm"] else limits["confirm_threshold_usd"], done, status=403)
    return found


def autonomous_on(limits: Dict[str, Any]) -> bool:
    """External assistants may spend only once the owner has set an amount per assignment and a monthly allowance."""
    daily = limits["autonomous_daily_usd"]
    return limits["autonomous_per_assignment_usd"] > 0 and limits["autonomous_monthly_usd"] > 0 and (daily is None or daily > 0)


ADVICE = {
    "per_request_limit": "Choose a lower intelligence level, a shorter look, a smaller mode or fewer models, or raise the limit in Spending.",
    "research_limit": "Turn research off for this question, or change the research limit in Spending.",
    "owner_approval_required": "Ask the owner to run it in the app, or request something smaller.",
}


def _blocked(conn: sqlite3.Connection, limit: Dict[str, Any], amount: float, estimate: Optional[Dict[str, Any]]) -> SpendingBlocked:
    used = f"${limit['spent_usd']:.2f} of ${limit['limit_usd']:.2f} used" if limit["spent_usd"] else f"${limit['limit_usd']:.2f}"
    where, params = limit.get("runs") or ("0", ())
    unknown = conn.execute(f"SELECT COALESCE(SUM(bound_usd), 0) FROM calls JOIN runs ON runs.id = run_id WHERE runs.status != 'active' AND {_OPEN}"
                           f" AND run_id IN (SELECT id FROM runs WHERE {where})", params).fetchone()[0]
    return SpendingBlocked(
        limit["code"], " ".join(t for t in (
            f"{limit['what']}: {used}. This needs up to ${amount:.2f}, which would exceed it. Nothing was changed or sent.",
            f"${unknown:.2f} of what is used is for calls whose real cost isn't known; “Compare with OpenRouter” in Spending may release it."
            if unknown >= 0.005 else "", ADVICE.get(limit["code"], "")) if t),
        status=limit.get("status", 402), rule=f"{limit['what']} ({used})", estimate=estimate)


def _research_limit(conn: sqlite3.Connection, limits: Dict[str, Any]) -> Dict[str, Any]:
    cap, spent = limits["research_daily_limit_usd"], _research_since(conn, _period_starts(limits["timezone"])["day"])
    return {"code": "research_limit", "what": "Today's web research budget", "limit_usd": cap, "spent_usd": spent,
            "left_usd": round(cap - spent, 6)}


def _exceeded(conn: sqlite3.Connection, estimate: Dict[str, Any], limits: Dict[str, Any], applicable: List[Dict[str, Any]]) -> List[tuple]:
    """(limit, amount) for every limit this estimate would break."""
    amount = estimate["total_usd"]
    broken = [(l, amount) for l in applicable if amount > l["left_usd"] + 1e-9]
    if estimate.get("research_usd"):
        research = _research_limit(conn, limits)
        if estimate["research_usd"] > research["left_usd"] + 1e-9:
            broken.append((research, estimate["research_usd"]))
    return broken


def allowance(project_id: Optional[str] = None, project_budget: Optional[Dict[str, Any]] = None, source: str = "owner",
              agent_budget: Optional[Dict[str, Any]] = None, assignment_id: Optional[str] = None,
              exception_usd: Optional[float] = None) -> Dict[str, Any]:
    """
    The most a run could be approved for right now: {"usd", "code" and "what"
    of the limit that sets it, "research_usd" left for web research today}.
    """
    limits = settings_store.get_spending_limits()
    with connection() as conn:
        tightest = min(_limits_for(conn, limits, project_id, project_budget, source, agent_budget, assignment_id), key=lambda l: l["left_usd"])
        research = _research_limit(conn, limits)["left_usd"]
    if exception_usd is not None and source == "owner" and limits["exceptions_enabled"]:
        return {"usd": exception_usd, "code": "exception", "what": "The one-time approval", "research_usd": exception_usd}
    return {"usd": max(0.0, tightest["left_usd"]), "code": tightest["code"], "what": tightest["what"], "research_usd": max(0.0, research)}


def problems(estimate: Dict[str, Any], project_id: Optional[str] = None, project_budget: Optional[Dict[str, Any]] = None,
             source: str = "owner", agent_budget: Optional[Dict[str, Any]] = None, assignment_id: Optional[str] = None) -> List[SpendingBlocked]:
    """Every rule that would block this estimate right now (confirmation aside). Reserves nothing."""
    limits = settings_store.get_spending_limits()
    if source.startswith("agent:") and not autonomous_on(limits):
        return [_autonomous_off()]
    with connection() as conn:
        applicable = _limits_for(conn, limits, project_id, project_budget, source, agent_budget, assignment_id)
        return [_blocked(conn, l, amount, estimate) for l, amount in _exceeded(conn, estimate, limits, applicable)]


def preview_problem(estimate: Dict[str, Any], *args: Any, **kwargs: Any) -> Optional[SpendingBlocked]:
    """The first rule that would block this estimate, or None."""
    return next(iter(problems(estimate, *args, **kwargs)), None)


def _autonomous_off() -> SpendingBlocked:
    return SpendingBlocked(
        "autonomous_disabled", "Paid consultations by external assistants are off. The owner turns them on by setting an amount per "
        "assignment and a monthly allowance in the app (Spending, Edit limits).", status=403)


def exception_problem(exception_usd: float, amount: float, source: str = "owner") -> Optional[SpendingBlocked]:
    """Whether a one-time approval above the limits can stand. It is the owner's alone, stated as an amount, and capped."""
    if source != "owner":
        return SpendingBlocked("owner_approval_required", "Only the owner can approve spending above the limits, in the app.", status=403)
    if not settings_store.get_spending_limits()["exceptions_enabled"]:
        return SpendingBlocked("exceptions_off", "One-time approvals above the limits are turned off. You can allow them in Spending, Edit limits.")
    if exception_usd > EXCEPTION_CEILING_USD:
        return SpendingBlocked("exception_too_large", f"A one-time approval can cover at most ${EXCEPTION_CEILING_USD:.0f}.")
    if amount > exception_usd + 1e-9:
        return SpendingBlocked("exception_too_small", f"This needs up to ${amount:.2f}, more than the ${exception_usd:.2f} approved.", status=409)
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
    assignment_id: Optional[str] = None,
    exception_usd: Optional[float] = None,
) -> str:
    """
    Atomically apply every spending rule and reserve the estimate.
    `assignment_id`: the assignment this run continues. `exception_usd`: the
    owner's one-time approval to go above the ordinary limits, up to this amount.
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
            is_agent = source.startswith("agent:")
            if is_agent and not autonomous_on(limits):
                raise _autonomous_off()
            applicable = _limits_for(conn, limits, project_id, project_budget, source, agent_budget, assignment_id)
            broken = _exceeded(conn, estimate, limits, applicable)
            if exception_usd is not None:
                problem = exception_problem(exception_usd, amount, source)
                if problem:
                    raise problem
            elif broken:
                raise _blocked(conn, *broken[0], estimate)
            # An assistant can't confirm on the owner's behalf; for it, the threshold is a limit like the others
            over = amount + _assignment_total(conn, assignment_id) > limits["confirm_threshold_usd"] + 1e-9
            if not is_agent and (force_confirmation or exception_usd is not None or limits["always_confirm"] or over) and (
                    approved_max_usd is None or approved_max_usd + 1e-9 < amount):
                raise SpendingBlocked(
                    "confirmation_required", f"This run could cost up to ${amount:.2f}. Please confirm before it is sent.",
                    status=409, estimate=estimate)
            run_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO runs (id, idempotency_key, conversation_id, config_name, status, created_at,"
                " reserved_usd, estimate_json, kind, project_id, source, assignment_id, exception_usd)"
                " VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, idempotency_key, conversation_id, config_name, _now(), amount, json.dumps(estimate), kind,
                 project_id, source, assignment_id or run_id, exception_usd if broken else None),
            )
            conn.execute("COMMIT")
            return run_id
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def abandon(run_id: str, error: str) -> None:
    """A run that could not be started: its money is free again, and so is its submission key."""
    finish_run(run_id, "failed", error)
    with connection() as conn:
        conn.execute("UPDATE runs SET idempotency_key = idempotency_key || '/' || id WHERE id = ?", (run_id,))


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

class Purse:
    """Money that paid calls draw on: the run's, or the part set aside for one model's lookups and answer."""

    def __init__(self, usd: float, web: bool = False):
        self.remaining = usd
        self.web = web        # its lookups may search the web, so it counts as web research
        self.open = True
        self.claim: Optional[Dict[str, Any]] = None  # the planned step it belongs to
        self.due = 0.0        # what later steps count on getting back from it


class PaidCall:
    def __init__(self, call_id: str, bound: float, price: Dict[str, Any], input_tokens: int, max_tokens: int, purse: Purse, research: bool,
                 claim: Optional[Dict[str, Any]] = None):
        self.id = call_id
        self.bound = bound
        self.price = price
        self.input_tokens = input_tokens
        self.max_tokens = max_tokens
        self.purse = purse
        self.research = research
        self.claim = claim


# Of money that no planned step needs, room to write at greater length counts this much against lookups:
# answers seldom need it and are paid for in any case, while lookups go as far as the money does
LENGTH_WEIGHT = 0.25


def _part(left: float, own: Dict[str, Any], beside: List[Dict[str, Any]], later: List[Dict[str, Any]]) -> float:
    """What a step may take of `left`: its own worst case, plus a fair part of what neither it nor the others need."""
    worst, others = own["max_cost_usd"], sum(p["max_cost_usd"] for p in beside)
    if left < worst + others:  # earlier steps took more than expected: share what is there
        return max(0.0, left) * worst / (worst + others)
    # Lookups may use what this step is likely to give back. Length may not: when models write more than planned, nothing comes back
    back = sum(p["max_cost_usd"] - p["likely_usd"] for p in [own, *beside]) if own.get("lookups") else 0.0
    spare = left - worst - others - max(0.0, sum(p["max_cost_usd"] for p in later) - back)
    use = lambda p: (p["room_usd"] - p["max_cost_usd"]) * (1.0 if p.get("lookups") else LENGTH_WEIGHT)
    wanted = sum(use(p) for p in [own, *beside, *later])
    return worst + (spare * use(own) / wanted if spare > 0 and wanted > 0 else 0.0)


# A call that can't get its planned output any more still runs with this share of it; with less, an answer would be cut off
LEAST_SHARE = 0.5


def _output_for(price: Dict[str, Any], tokens: int, planned: int, room: int, share: float, left: float, cached: bool) -> int:
    """A call's output limit: what its share of the money pays for, up to `room`. Less than planned only if money is short."""
    if call_bound(price, tokens, planned, 0, cached) <= share + 1e-9:
        return max(planned, min(room, affordable_output(price, tokens, share, cached)))
    for usd in (share, left):
        fits = affordable_output(price, tokens, usd, cached)
        if fits >= planned * LEAST_SHARE:
            return min(planned, fits)
    return planned  # refused by the check that follows


class RunTracker:
    """
    Gatekeeper for every paid call in one run.

    `planned` are the steps of the run's estimate. Each step may use its own
    worst case plus a fair part of the money that no planned step needs, in
    proportion to what it could use. So an answer isn't cut off while money is
    idle, and an early step can't use up what later ones need.
    """

    def __init__(self, run_id: str, reserved_usd: float, reasoning: Dict[str, str],
                 planned: Optional[List[Dict[str, Any]]] = None, research_usd: Optional[float] = None):
        self.run_id = run_id
        self.purse = Purse(reserved_usd)
        self.reasoning = reasoning or {}
        self.limits = settings_store.get_spending_limits()
        self.refused: List[Dict[str, str]] = []
        self._lock = threading.RLock()
        self._planned = [i for i in planned or [] if {"member", "room_usd", "likely_usd"} <= set(i)]
        self._order = {g: n for n, g in enumerate(dict.fromkeys(group_of(i["stage"]) for i in self._planned))}
        self._under_way: List[Dict[str, Any]] = []  # planned steps that have begun: see _claim
        self._extra: Dict[str, float] = {}  # group of steps -> what models that have answered gave back beyond what was due
        self._research_left = float("inf") if research_usd is None else research_usd
        self._closed = False

    @property
    def remaining(self) -> float:
        return self.purse.remaining

    def close(self) -> None:
        """The run is over. Nothing that was still under way may start another call."""
        with self._lock:
            self._closed = True

    def _claim(self, member: str, stage: str, web: bool = False) -> Optional[Dict[str, Any]]:
        """Take a step off the plan: {'item', 'usd': what it may use now, 'web'}. None if it wasn't planned."""
        group = group_of(stage)
        own = next((p for name in (member, base_model(member)) for p in self._planned
                    if group_of(p["stage"]) == group and p["member"] == name), None)
        if own is None:
            return None
        self._planned.remove(own)
        if group != "title":  # which runs beside the first step
            self._planned = [p for p in self._planned if self._order[group_of(p["stage"])] >= self._order[group]]
        beside, later, running = self._around(group)
        # Those that began just before it count as if they hadn't: the first to ask must not get more than the last
        beside += [c["item"] for c in running]
        usd = _part(self.remaining + sum(c["usd"] for c in running), own, beside, later)
        if web and self._research_left != float("inf"):  # members share what is left for web research in the same way
            usd = min(usd, _part(self._research_left + sum(c["usd"] for c in running if c["web"]), own,
                                 *([p for p in ps if p.get("web")] for ps in (beside, later))))
        return {"item": own, "usd": usd, "web": web}

    def _around(self, group: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Planned steps beside those of a group, planned later ones, and those of the group that are under way."""
        beside = [p for p in self._planned if group_of(p["stage"]) in (group, "title")]
        return beside, [p for p in self._planned if p not in beside], [c for c in self._under_way if group_of(c["item"]["stage"]) == group]

    @contextmanager
    def pot(self, member: str, stage: str, web: bool = False):
        """
        Set one model's part of the money aside for its lookups and the answer
        that follows, so members working at the same time don't take it from
        each other. What it doesn't use goes back to the run.
        """
        with self._lock:
            claim = self._claim(member, stage, web)
            most = min(self.remaining, self._research_left) if web else self.remaining
            usd = max(0.0, min(most, claim["usd"]) if claim else most)
            self.purse.remaining -= usd
            if web:
                self._research_left -= usd
            pot = Purse(usd, web)
            if claim:
                pot.claim, claim["usd"] = claim, usd
                pot.due = claim["item"]["max_cost_usd"] - claim["item"]["likely_usd"]
                self._under_way.append(claim)
        token = current_pot.set(pot)
        try:
            yield pot
        finally:
            current_pot.reset(token)
            with self._lock:
                self.purse.remaining += pot.remaining
                if web:
                    self._research_left += pot.remaining
                self._extra[group_of(stage)] = self._extra.get(group_of(stage), 0.0) + pot.remaining - pot.due
                pot.remaining, pot.open = 0.0, False
                self._under_way = [c for c in self._under_way if c is not claim]

    def top_up(self, pot: Purse, usd: float) -> bool:
        """
        Add to a pot what one more turn of lookups lacks, from what models that
        have answered in the same step left over beyond what later steps count
        on. False, and nothing changes, if there isn't enough.
        """
        with self._lock:
            if self._closed or not pot.open or pot.claim is None:
                return False
            group = group_of(pot.claim["item"]["stage"])
            beside, later, running = self._around(group)

            def spare(left: float, web: bool = False) -> float:
                total = lambda items, key: sum(i[key] for i in items if i.get("web") or not web)
                at_work = [c["item"] for c in running]
                back = total(at_work, "max_cost_usd") - total(at_work, "likely_usd")
                return left - total(beside, "max_cost_usd") - max(0.0, total(later, "max_cost_usd") - back)
            if usd > min(self._extra.get(group, 0.0), spare(self.purse.remaining),
                         spare(self._research_left, web=True) if pot.web else float("inf")):
                return False
            self._extra[group] -= usd
            self.purse.remaining -= usd
            if pot.web:
                self._research_left -= usd
            pot.remaining += usd
            pot.claim["usd"] += usd
            return True

    def quote(self, model: str, stage: str, messages: List[Dict[str, Any]], effort: Optional[str], extra_tokens: int = 0,
              cached: bool = False, length: float = 1.0) -> Dict[str, Any]:
        """Worst case of a possible call at `length` of its planned output, project context included. Reserves nothing."""
        max_tokens = math.ceil(output_cap(self.limits, stage, effort or self.reasoning.get(model), base_model(model)) * length)
        tokens = messages_tokens(with_project_context(messages, stage)) + extra_tokens
        return {"usd": call_bound(price_for(model), tokens, max_tokens, cached=cached), "max_tokens": max_tokens, "input_tokens": tokens}

    def begin_call(self, model: str, stage: str, messages: List[Dict[str, Any]], effort: Optional[str] = None, searches: int = 0,
                   extra_tokens: int = 0, cached: bool = False, keep_usd: Optional[float] = None,
                   most_tokens: Optional[int] = None) -> Optional[PaidCall]:
        """
        Reserve money for a call and fix its output limit. Returns None (and
        records why) if it must not be sent. `keep_usd`: money of its pot this
        call must leave for what follows. `most_tokens`: the longest output that
        this was worked out for, up to the length of an answer, because a model
        may well answer in a lookup turn.
        """
        member, model = model, base_model(model)
        try:
            price = price_for(model)
        except CostBoundError as e:
            self._record_blocked(model, stage, str(e))
            return None
        effort = effort or self.reasoning.get(member)
        tokens = messages_tokens(messages) + extra_tokens
        planned = output_cap(self.limits, stage, effort, model)
        pot = current_pot.get()
        pot = pot if pot is not None and pot.open else None
        purse = pot or self.purse
        research = bool(searches) or bool(pot and pot.web)
        apart = research and not (pot and pot.web)  # a pot for web research was taken off the research budget as a whole
        with self._lock:
            if self._closed:
                print(f"Not sent: the run of this {stage} call to {model} is over")
                return None
            claim = None if pot else self._claim(member, stage)
            share = purse.remaining if pot else claim and claim["usd"]
            left = min(purse.remaining, self._research_left) if apart else purse.remaining
            left -= keep_usd or 0.0
            max_tokens = planned
            if not searches:
                roomy = share is not None and self.limits["flexible_output"] and (stage not in GROUP or most_tokens)
                room = output_room(planned, stage, effort, model) if roomy else planned
                if most_tokens:
                    planned, room = min(planned, most_tokens), min(room, most_tokens)
                context = (models_catalog.get_model(model) or {}).get("context_length")
                if context:  # question and answer share it
                    room = min(room, max(planned, int(context) - tokens))
                max_tokens = _output_for(price, tokens, planned, room, min(left, left if share is None else share), left, cached)
            bound = call_bound(price, tokens, max_tokens, searches, cached)
            if bound > left + 1e-9:
                short = apart and self._research_left < purse.remaining
                self._record_blocked(model, stage, (
                    f"Skipped: could cost up to ${bound:.4f}, more than the ${max(0.0, left):.4f} "
                    f"left {'for web research' if short else 'of the amount approved for this run'}."))
                return None
            purse.remaining -= bound
            if apart:
                self._research_left -= bound
            if claim:
                claim["usd"] = bound
                self._under_way.append(claim)
        call_id = str(uuid.uuid4())
        with connection() as conn:
            conn.execute(
                "INSERT INTO calls (id, run_id, model, stage, status, bound_usd, created_at, effort, searches, max_tokens, key_tag)"
                " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
                (call_id, self.run_id, model, stage, bound, _now(), effort, searches if research else None, max_tokens, _key_tag()),
            )
        return PaidCall(call_id, bound, price, tokens, max_tokens, purse, research, claim)

    def _record_blocked(self, model: str, stage: str, reason: str) -> None:
        self.refused.append({"model": model, "stage": stage, "reason": reason})
        with connection() as conn:
            conn.execute(
                "INSERT INTO calls (id, run_id, model, stage, status, bound_usd, error, created_at, finished_at)"
                " VALUES (?, ?, ?, ?, 'blocked', 0, ?, ?, ?)",
                (str(uuid.uuid4()), self.run_id, model, stage, reason, _now(), _now()),
            )

    def note_generation(self, call: PaidCall, generation_id: Optional[str]) -> None:
        """The provider's id for a request, stored while it runs: if the outcome never arrives, its cost can be looked up."""
        with connection() as conn:
            conn.execute("UPDATE calls SET generation_id = ? WHERE id = ?", (generation_id, call.id))

    def finish_call(
        self,
        call: PaidCall,
        status: str,
        usage: Optional[Dict[str, Any]] = None,
        http_status: Optional[int] = None,
        error: Optional[str] = None,
        generation_id: Optional[str] = None,
        served_model: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> float:
        """
        Record the outcome and return what it counts against the approved maximum. status: 'ok' (response received),
        'rejected' (provider refused before generating; not billed) or 'unknown'.
        """
        cost = source = None
        prompt_tokens = completion_tokens = reasoning_tokens = cached_tokens = searches = None
        if usage:
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            cached_tokens = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            searches = _searches_reported(usage)
            if isinstance(usage.get("cost"), (int, float)):
                cost, source = float(usage["cost"]), "provider"
                if usage.get("is_byok"):  # with an own provider key, that provider bills the rest directly
                    upstream = (usage.get("cost_details") or {}).get("upstream_inference_cost")
                    cost += float(upstream) if isinstance(upstream, (int, float)) else 0.0
            elif isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
                rate_in, rate_out = rates(call.price, prompt_tokens)
                cost = (prompt_tokens * rate_in + completion_tokens * rate_out) / 1_000_000
                cost += (searches or 0) * WEB_SEARCH_MAX_PRICE_USD
                cost, source = round(cost + call.price["request"], 8), "computed"

        with connection() as conn:
            conn.execute(
                "UPDATE calls SET status = ?, cost_usd = ?, cost_source = ?, prompt_tokens = ?,"
                " completion_tokens = ?, reasoning_tokens = ?, cached_tokens = ?, generation_id = COALESCE(?, generation_id),"
                " http_status = ?, error = ?, finished_at = ?, searches = COALESCE(?, searches), served_model = ?, provider = ?"
                " WHERE id = ?",
                (status, cost, source, prompt_tokens, completion_tokens, reasoning_tokens, cached_tokens,
                 generation_id, http_status, error, _now(), searches, served_model, provider, call.id),
            )

        # Unused money returns for later steps. A call that cost more than its
        # bound uses up the excess too, so the run as a whole stays within what
        # was approved (later calls are refused instead).
        if status == "rejected":
            counted = 0.0
        elif status == "ok" and cost is not None:
            counted = cost
        else:
            counted = call.bound
        with self._lock:
            self._under_way = [c for c in self._under_way if c is not call.claim]
            (call.purse if call.purse.open else self.purse).remaining += call.bound - counted
            if call.research and (call.purse is self.purse or not call.purse.open):
                self._research_left += call.bound - counted
        return counted


def _searches_reported(usage: Dict[str, Any]) -> Optional[int]:
    for key in ("server_tool_use_details", "server_tool_use"):
        found = (usage.get(key) or {}).get("web_search_requests")
        if isinstance(found, int):
            return found
    return None


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _load_runs(conn: sqlite3.Connection, where: str = "", params: tuple = ()) -> List[Dict[str, Any]]:
    """Runs, newest first, with their calls."""
    runs = conn.execute(f"SELECT * FROM runs {where} ORDER BY created_at DESC, rowid DESC", params).fetchall()
    calls: Dict[str, List[sqlite3.Row]] = {run["id"]: [] for run in runs}
    for call in conn.execute(f"SELECT * FROM calls WHERE run_id IN (SELECT id FROM runs {where}) ORDER BY created_at, rowid", params):
        calls[call["run_id"]].append(call)
    return [{"run": run, "calls": calls[run["id"]]} for run in runs]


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
    return {k: round(v, 6) if isinstance(v, float) else v for k, v in d.items()}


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
        "assignment_id": run["assignment_id"] or run["id"],
        "exception_usd": run["exception_usd"],
        "typical_usd": json.loads(run["estimate_json"]).get("typical_usd"),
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
            "effort": c["effort"], "searches": c["searches"], "max_tokens": c["max_tokens"],
            "cached_tokens": c["cached_tokens"], "served_model": c["served_model"], "provider": c["provider"],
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


def is_active(conversation_id: str) -> bool:
    with connection() as conn:
        return conn.execute("SELECT 1 FROM runs WHERE conversation_id = ? AND status = 'active' LIMIT 1", (conversation_id,)).fetchone() is not None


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
        "accuracy": _accuracy([r for r in rows if r["run"]["created_at"] >= since]),
        # Calls still counted at their worst case because their outcome never arrived
        "unsettled": sum(1 for r in rows if r["run"]["status"] != "active" for c in r["calls"] if _open(c)),
    }


LEARN_FROM = 40       # latest finished runs of a kind that are compared
LEARN_AFTER = 5       # fewer say too little


def _looks_up(estimate: Dict[str, Any]) -> bool:
    return any(i.get("lookups") for i in estimate.get("items") or [])


def experience(kind: str, lookups: bool = False) -> Optional[Dict[str, Any]]:
    """
    How the first guess of a usual cost compared with what this app's own
    finished runs of a kind really cost: {"factor", "runs"}, or None while there
    are too few. Runs in which models looked things up are judged apart from the
    others. Only the "usually about" figure follows it, never a limit.
    """
    with connection() as conn:
        rows = conn.execute(
            f"SELECT estimate_json, {_RUN_AMOUNT} AS spent FROM runs WHERE kind = ? AND status = 'completed'"
            " AND NOT EXISTS (SELECT 1 FROM calls WHERE run_id = runs.id AND status IN ('unknown', 'blocked'))"
            " ORDER BY created_at DESC LIMIT ?", (kind, LEARN_FROM * 5)).fetchall()
    runs = [(e.get("typical_base_usd"), r["spent"]) for r in rows for e in [json.loads(r["estimate_json"])] if _looks_up(e) == lookups]
    ratios = [spent / guess for guess, spent in runs[:LEARN_FROM] if guess and spent]
    if len(ratios) < LEARN_AFTER:
        return None
    return {"factor": round(min(5.0, max(0.2, statistics.median(ratios))), 3), "runs": len(ratios)}


def with_experience(estimate: Dict[str, Any], kind: str) -> Dict[str, Any]:
    """The estimate with its usual cost corrected by experience(). What is reserved stays as it was."""
    guess, most = estimate["typical_usd"], estimate["total_usd"]
    known = experience(kind, _looks_up(estimate))
    factor = known["factor"] if known else 1.0
    if guess * factor > most:  # it would use more if it could, and will stop at the approved maximum
        factor = most / guess
    scaled = lambda rows: [{**r, "typical_usd": round(r["typical_usd"] * factor, 6)} for r in rows]  # noqa: E731
    return {**estimate, "typical_base_usd": min(guess, most), "typical_runs": known["runs"] if known else 0,
            "typical_usd": min(most, round(guess * factor, 6)),
            "by_model": scaled(estimate["by_model"]), "by_stage": scaled(estimate["by_stage"]),
            "reasoning_usd": round(estimate["reasoning_usd"] * factor, 6)}


def _accuracy(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Approved, expected and actual cost of finished runs, so the owner can judge the estimates."""
    out = {"runs": 0, "approved_usd": 0.0, "expected_usd": 0.0, "actual_usd": 0.0, "over_approved": 0}
    for r in rows:
        expected = json.loads(r["run"]["estimate_json"]).get("typical_usd")
        if r["run"]["status"] != "completed" or not expected:
            continue
        spent = _run_amount(r["run"], r["calls"])
        out["runs"] += 1
        out["approved_usd"] += r["run"]["reserved_usd"]
        out["expected_usd"] += expected
        out["actual_usd"] += spent
        out["over_approved"] += spent > r["run"]["reserved_usd"] + 1e-6
    return _round(out)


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
        "autonomous_on": autonomous_on(limits), "autonomous_per_assignment_usd": limits["autonomous_per_assignment_usd"],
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
            "key_limit_remaining_usd": None, "key_limit_usd": None, "key_day_usd": None, "key_month_usd": None, "error": None,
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
                        # What OpenRouter itself counted for this key, in UTC days and months
                        for period, field in (("day", "usage_daily"), ("month", "usage_monthly")):
                            if isinstance(data.get(field), (int, float)):
                                own_key = data.get(f"byok_{field}")
                                result[f"key_{period}_usd"] = round(data[field] + (own_key if isinstance(own_key, (int, float)) else 0.0), 6)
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


# ---------------------------------------------------------------------------
# Reconciliation (read-only lookups, only when the owner asks)
# ---------------------------------------------------------------------------

RECONCILE_CALLS = 60


async def _generation(client: httpx.AsyncClient, generation_id: str) -> Optional[Dict[str, Any]]:
    """OpenRouter's own record of one request, or None if it has none (yet)."""
    r = await client.get(OPENROUTER_GENERATION_URL, params={"id": generation_id}, headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json().get("data") or {}
    return data if isinstance(data.get("total_cost"), (int, float)) else None


# A request that got an error is over; one whose connection was lost may still be running at the provider
SETTLE_AFTER_MINUTES, SETTLE_LOST_AFTER_MINUTES = 10, 60


def _settle_by_totals(balance: Dict[str, Any]) -> tuple:
    """
    For calls OpenRouter has no record of. Everything billed to the key is in
    OpenRouter's totals, so none of them can have cost more than the total
    leaves beyond the costs already confirmed: often nothing, as after an
    outage. Returns (calls that cost nothing, USD no longer counted).
    """
    settled, released, now = 0, 0.0, datetime.now(timezone.utc)
    error_by, lost_by = ((now - timedelta(minutes=m)).isoformat(timespec="seconds") for m in (SETTLE_AFTER_MINUTES, SETTLE_LOST_AFTER_MINUTES))
    with connection() as conn:
        for period, start in _period_starts("UTC", now).items():
            total = balance.get(f"key_{period}_usd")
            if total is None:
                continue
            known = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM calls WHERE created_at >= ? AND key_tag = ? AND status = 'ok'"
                                 " AND cost_source = 'provider'", (start, _key_tag())).fetchone()[0]
            if total + 0.0005 < known:  # the total is behind: it proves nothing
                continue
            most = max(0.0, round(total - known, 6))
            for call in conn.execute(
                    f"SELECT calls.id, bound_usd FROM calls JOIN runs ON runs.id = run_id WHERE runs.status != 'active' AND {_OPEN} AND bound_usd > ?"
                    " AND calls.created_at >= ? AND key_tag = ? AND calls.finished_at < CASE WHEN http_status IS NULL THEN ? ELSE ? END",
                    (most, start, _key_tag(), lost_by, error_by)).fetchall():
                nothing = most < 0.0005
                conn.execute(
                    "UPDATE calls SET bound_usd = ?, status = CASE WHEN ? THEN 'rejected' ELSE status END, error = COALESCE(error || '; ', '') || ? WHERE id = ?",
                    (most, nothing, "not billed, by OpenRouter's total for the key" if nothing else
                     f"cost at most ${most:.2f}, by OpenRouter's total for the key", call["id"]))
                settled += nothing
                released += call["bound_usd"] - (0.0 if nothing else most)
    return settled, released


async def reconcile() -> Dict[str, Any]:
    """
    Settle calls that are still counted at their worst case, by asking
    OpenRouter what each really cost, and compare the ledger with OpenRouter's
    own totals for the key. Sends no model request and costs nothing.
    """
    result: Dict[str, Any] = {"settled": 0, "released_usd": 0.0, "open": 0, "error": None, "ledger": None, "provider": None}
    if not OPENROUTER_API_KEY:
        return {**result, "error": "OPENROUTER_API_KEY is not set"}
    with connection() as conn:
        open_calls = conn.execute(
            f"SELECT calls.id, generation_id, bound_usd FROM calls JOIN runs ON runs.id = run_id WHERE runs.status != 'active'"
            f" AND generation_id IS NOT NULL AND {_OPEN} ORDER BY calls.created_at DESC LIMIT ?", (RECONCILE_CALLS,)).fetchall()
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            for call in open_calls:
                found = await _generation(client, call["generation_id"])
                if found is None:
                    continue
                cost = float(found["total_cost"])
                upstream = found.get("upstream_inference_cost")
                if found.get("is_byok") and isinstance(upstream, (int, float)):
                    cost += float(upstream)
                with connection() as conn:
                    conn.execute(
                        "UPDATE calls SET status = 'ok', cost_usd = ?, cost_source = 'provider', prompt_tokens = COALESCE(?, prompt_tokens),"
                        " completion_tokens = COALESCE(?, completion_tokens), reasoning_tokens = COALESCE(?, reasoning_tokens),"
                        " served_model = COALESCE(?, served_model), provider = COALESCE(?, provider),"
                        " error = COALESCE(error, 'no answer received') WHERE id = ?",
                        (cost, found.get("native_tokens_prompt"), found.get("native_tokens_completion"), found.get("native_tokens_reasoning"),
                         found.get("model"), found.get("provider_name"), call["id"]))
                result["settled"] += 1
                result["released_usd"] = round(result["released_usd"] + call["bound_usd"] - cost, 6)
    except httpx.HTTPError as e:
        result["error"] = f"OpenRouter's records could not be read ({type(e).__name__})."
    balance = await get_balance(force=True)
    settled, released = _settle_by_totals(balance)
    result.update(settled=result["settled"] + settled, released_usd=round(result["released_usd"] + released, 6))
    # OpenRouter counts UTC days and months, whatever the app's own time zone
    starts = _period_starts("UTC")
    with connection() as conn:
        result["open"] = conn.execute(f"SELECT COUNT(*) FROM calls JOIN runs ON runs.id = run_id WHERE runs.status != 'active' AND {_OPEN}").fetchone()[0]
        result["ledger"] = {p: round(conn.execute(
            f"SELECT COALESCE(SUM({_CALL_AMOUNT}), 0) FROM calls WHERE created_at >= ?", (starts[p],)).fetchone()[0], 6) for p in ("day", "month")}
    result["provider"] = {p: balance[f"key_{p}_usd"] for p in ("day", "month")}
    return result
