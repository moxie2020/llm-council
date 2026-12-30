"""External assistants: access tokens, permissions, allowances and activity.

An assistant (Claude Code, Codex, ...) gets its own token with explicit scopes,
an explicit list of projects and its own spending allowance, all empty or zero
until the owner sets them. Only a hash of the token is stored. The file is not
part of backups, so restoring old data can never revive a revoked token.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from . import spending
from .config import AGENTS_PATH
from .durable import atomic_write_json

SCOPES = {
    "consult": "Ask models and convene the council (paid, within its allowance)",
    "research": "Commission web research (paid, within its allowance)",
    "knowledge": "Read the projects you select: search, decisions and briefs",
}
BUDGETS = ("per_request_usd", "daily_usd", "monthly_usd")
TOKEN_PREFIX = "council_"

CALLS_PER_HOUR = 200          # any tool
CONSULTATIONS_PER_HOUR = 10   # paid tools
DUPLICATE_HOURS = 24
SIMILAR = 0.6                 # share of words in common that makes two questions parts of one job
UNNAMED = "agent-open:"       # assignments an assistant gave no name

_lock = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> List[Dict[str, Any]]:
    if not os.path.exists(AGENTS_PATH):
        return []
    with open(AGENTS_PATH) as f:
        return json.load(f)


def _save(agents: List[Dict[str, Any]]) -> None:
    atomic_write_json(AGENTS_PATH, agents)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # tokens carry 256 random bits, so no salt or stretching


def _public(agent: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in agent.items() if k != "token_hash"}


def list_agents() -> List[Dict[str, Any]]:
    with _lock:
        return [_public(a) for a in _load()]


def create(name: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Returns the agent plus its token, which is shown this once and never stored."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    agent = {"id": uuid.uuid4().hex[:12], "name": name, "scopes": [], "project_ids": [],
             **{b: 0.0 for b in BUDGETS}, **settings, "enabled": True, "created_at": _now(), "last_used_at": None,
             "token_hash": _hash(token)}
    with _lock:
        _save([*_load(), agent])
    return {**_public(agent), "token": token}


def get(agent_id: str) -> Optional[Dict[str, Any]]:
    return next((a for a in list_agents() if a["id"] == agent_id), None)


def seen(agent_id: str) -> Optional[Dict[str, Any]]:
    """An enabled assistant that has just signed in, with its last use noted (to the minute)."""
    with _lock:
        agents = _load()
        agent = next((a for a in agents if a["id"] == agent_id), None)
        if agent is None or not agent["enabled"]:
            return None
        if (agent["last_used_at"] or "")[:16] != _now()[:16]:
            agent["last_used_at"] = _now()
            _save(agents)
        return _public(agent)


def update(agent_id: str, changes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    with _lock:
        agents = _load()
        agent = next((a for a in agents if a["id"] == agent_id), None)
        if agent is None:
            return None
        agent.update(changes)
        _save(agents)
        return _public(agent)


def delete(agent_id: str) -> bool:
    """Revoke for good. Its past activity and spending stay on record."""
    with _lock:
        agents = _load()
        kept = [a for a in agents if a["id"] != agent_id]
        if len(kept) == len(agents):
            return False
        _save(kept)
        return True


def authenticate(authorization: Optional[str]) -> Optional[Dict[str, Any]]:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip().startswith(TOKEN_PREFIX):
        return None
    digest = _hash(token.strip())
    with _lock:
        agent = next((a for a in _load() if hmac.compare_digest(a["token_hash"], digest)), None)
        return seen(agent["id"]) if agent else None


# --- Activity (in the spending database) --------------------------------------------

def record(agent: Dict[str, Any], tool: str, outcome: str, detail: str = "", conversation_id: Optional[str] = None,
           fingerprint: Optional[str] = None) -> None:
    with spending.connection() as conn:
        conn.execute(
            "INSERT INTO agent_activity (agent_id, agent_name, tool, outcome, detail, conversation_id, fingerprint, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (agent["id"], agent["name"], tool, outcome, detail[:500], conversation_id, fingerprint, _now()))


def activity(limit: int = 100) -> List[Dict[str, Any]]:
    with spending.connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, agent_id, agent_name, tool, outcome, detail, conversation_id, created_at"
            " FROM agent_activity ORDER BY id DESC LIMIT ?", (limit,))]


def _since(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


def rate_problem(agent: Dict[str, Any], paid: bool) -> Optional[str]:
    with spending.connection() as conn:
        calls = conn.execute("SELECT count(*) FROM agent_activity WHERE agent_id = ? AND created_at >= ?",
                             (agent["id"], _since(1))).fetchone()[0]
        if calls >= CALLS_PER_HOUR:
            return f"Limit of {CALLS_PER_HOUR} requests an hour reached. Try again later."
        if not paid:
            return None
        started = conn.execute(
            "SELECT count(*) FROM agent_activity WHERE agent_id = ? AND outcome = 'started' AND created_at >= ?",
            (agent["id"], _since(1))).fetchone()[0]
        if started >= CONSULTATIONS_PER_HOUR:
            return f"Limit of {CONSULTATIONS_PER_HOUR} consultations an hour reached. Try again later."
        active = conn.execute("SELECT count(*) FROM runs WHERE source = ? AND status = 'active'",
                              (f"agent:{agent['id']}",)).fetchone()[0]
        return "Another consultation is still running. Wait for its result before starting a new one." if active else None


def _words(text: str) -> set:
    return set(re.findall(r"\w{3,}", text[:500].lower()))


def assignment(agent: Dict[str, Any], project_id: Optional[str], name: Optional[str], question: str) -> str:
    """
    The assignment a consultation counts towards; all its parts share one allowance.
    The same name always means the same assignment. Without a name it is what this
    assistant was doing in the same project during the last day, and a question much
    like a recent one joins that one's assignment whatever it is called, so
    splitting or rewording a job doesn't multiply the money for it.
    """
    source, wanted = f"agent:{agent['id']}", _words(question)
    with spending.connection() as conn:
        recent = conn.execute(
            "SELECT a.detail, r.assignment_id, r.project_id FROM agent_activity a JOIN runs r ON r.conversation_id = a.conversation_id"
            " WHERE a.agent_id = ? AND a.outcome = 'started' AND a.created_at >= ? AND r.source = ? ORDER BY a.id DESC",
            (agent["id"], _since(DUPLICATE_HOURS), source)).fetchall()
    for row in recent:
        words = _words(row["detail"])
        if row["project_id"] == project_id and wanted and len(wanted & words) >= SIMILAR * len(wanted | words):
            return row["assignment_id"]
    if name:
        return f"{source}:{hashlib.sha256(f'{project_id}|{chr(32).join(name.lower().split())}'.encode()).hexdigest()[:16]}"
    unnamed = next((r["assignment_id"] for r in recent if r["project_id"] == project_id and r["assignment_id"].startswith(UNNAMED)), None)
    return unnamed or f"{UNNAMED}{uuid.uuid4()}"


def find_duplicate(agent: Dict[str, Any], fingerprint: str) -> Optional[str]:
    """Conversation of the same request made by this assistant recently and not failed."""
    with spending.connection() as conn:
        row = conn.execute(
            "SELECT a.conversation_id FROM agent_activity a JOIN runs r ON r.conversation_id = a.conversation_id"
            " WHERE a.agent_id = ? AND a.fingerprint = ? AND a.outcome = 'started' AND a.created_at >= ?"
            " AND r.status IN ('active', 'completed') ORDER BY a.id DESC LIMIT 1",
            (agent["id"], fingerprint, _since(DUPLICATE_HOURS))).fetchone()
        return row["conversation_id"] if row else None
