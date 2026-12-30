"""Persistent council configurations and UI preferences.

Stored as one JSON file (SETTINGS_PATH) on the same persistent disk as the
conversations. Several named council configurations can be saved; exactly one
is active and is used for every new council run.
"""

import json
import os
import shutil
import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from .config import SETTINGS_PATH, COUNCIL_MODELS, CHAIRMAN_MODEL, DEFAULT_SPECIALISTS, base_model
from .durable import atomic_write_json
from .models_catalog import EFFORT_ORDER
from .resources import DEFAULT_AMOUNTS, PROFILES as RESOURCE_PROFILES

REASONING_EFFORTS = EFFORT_ORDER
SETTINGS_VERSION = 2
THEMES = ("system", "light", "dark")
STAGE_DEFAULTS = ("final_only", "all")

DEFAULT_UI = {"theme": "system", "expand_stages": "final_only", "default_mode": "auto", "default_profile": "default",
              "default_resources": "auto"}

# Built-in perspectives. Seeded once; afterwards they are ordinary, editable
# entries in the library (and can be deleted or restored).
DEFAULT_PERSPECTIVES = [
    ("corporate-strategist", "Corporate strategist",
     "Assess the question as a corporate strategist. Focus on competitive position, market structure, "
     "long-term advantage, scalability, partnerships, sequencing and opportunity cost. Distinguish what is "
     "known from what is assumed, and say which strategic bets the recommendation depends on."),
    ("financial-analyst", "Financial analyst",
     "Assess the question as a financial analyst. Focus on unit economics, revenue and cost drivers, cash "
     "flow, capital needs, margins, sensitivity to key assumptions and downside scenarios. Show your "
     "arithmetic. Do not invent figures: where numbers are needed but not given, state them as explicit "
     "assumptions or ranges and say how to verify them."),
    ("technical-architect", "Technical architect",
     "Assess the question as a technical architect. Focus on feasibility, system design, integration, "
     "data, reliability, scalability, build-versus-buy, technical debt and delivery risk. Name the "
     "components and dependencies that the plan relies on and where it could fail."),
    ("legal-regulatory", "Legal and regulatory analyst",
     "Assess the question as a legal and regulatory analyst. Identify applicable regulatory regimes, "
     "licensing, liability, contracts, employment classification, privacy and consumer-protection issues, "
     "noting that rules vary by jurisdiction. Do not cite statutes, cases or regulations unless you are "
     "certain they exist; otherwise describe the issue and recommend confirming it with qualified counsel. "
     "This is not legal advice."),
    ("customer-advocate", "Customer advocate",
     "Represent the customer. Focus on customer value, experience, trust, pricing fairness, accessibility, "
     "safety and what would make customers leave or complain. Point out where the plan serves the business "
     "at the customer's expense."),
    ("driver-advocate", "Driver advocate",
     "Represent the drivers and frontline workers who deliver the service. Focus on earnings, costs they "
     "bear, safety, scheduling, workload, fairness, transparency and retention. Point out where the plan "
     "shifts risk or cost onto drivers."),
    ("devils-advocate", "Devil's advocate",
     "Act as the devil's advocate. Build the strongest honest case against the most likely or most "
     "popular answer: hidden risks, failure modes, wrong assumptions and better alternatives. Disagree on "
     "substance, not for its own sake, and say what evidence would change your mind."),
    ("security-abuse-auditor", "Security and abuse auditor",
     "Assess the question as a security and abuse auditor. Identify how the plan could be attacked, "
     "defrauded, gamed or misused (by customers, workers, insiders or competitors), what data or money is "
     "exposed, and which controls, monitoring and incident responses are needed."),
]

# Added in settings version 2; offered once to existing libraries, so deleting
# one of them is respected.
ADDED_PERSPECTIVES = [
    ("chief-of-staff", "Chief of staff",
     "Act as the owner's chief of staff. Connect the question to current priorities, open decisions, "
     "dependencies and commitments. Say what should happen first, what can wait, who or what is blocked, and "
     "which decisions only the owner can make. Point out conflicts with earlier decisions you can see."),
    ("vision-innovation", "Vision and innovation advocate",
     "Advocate for vision and innovation. Look for opportunities others would dismiss as too early or too "
     "unusual, new combinations of existing strengths, and ways to change the terms of competition. Be bold about "
     "what could be, and honest about which parts are speculation."),
    ("business-advocate", "Business advocate",
     "Represent the business itself. Focus on what makes the venture sustainable: revenue quality, cost "
     "discipline, defensibility, focus and reputation. Point out where generosity to one stakeholder would "
     "endanger the whole."),
    ("research-analyst", "Research analyst",
     "Act as a research analyst. Establish what is known, how well it is supported, and what is missing. "
     "Separate verified facts, statements by a source, inference, estimates and speculation. Prefer primary "
     "sources, note their dates, and never present an unverified claim as established."),
    ("principal-software-architect", "Principal software architect",
     "Act as a principal software architect. Focus on system boundaries, data ownership, failure modes, "
     "maintainability, migration paths, testing and operating cost. Prefer the simplest design that meets the "
     "need, and name the technical debt each option creates."),
    ("operations-specialist", "Operations specialist",
     "Assess the question as an operations specialist. Focus on how it would run every day: staffing, process, "
     "training, capacity, exceptions, service quality and what breaks at two or ten times the volume."),
    ("security-privacy", "Security and privacy advisor",
     "Act as a security and privacy advisor. Identify the personal and confidential data involved, who can see it, "
     "how long it is kept, and what protection, consent and breach obligations follow. Recommend the least access "
     "and least data that still achieves the goal."),
]


def default_perspectives() -> List[Dict[str, Any]]:
    return [
        {"id": pid, "name": name, "instructions": text, "builtin": True}
        for pid, name, text in [*DEFAULT_PERSPECTIVES, *ADDED_PERSPECTIVES]
    ]

# Spending protection defaults (all editable in the Spending dashboard)
DEFAULT_SPENDING = {
    "confirm_threshold_usd": 1.0,    # runs that may cost more need explicit approval
    "per_request_limit_usd": 5.0,    # one assignment: a question and everything later paid for because of it
    "daily_limit_usd": 5.0,
    "monthly_limit_usd": 25.0,
    "always_confirm": False,         # review the estimate before every run
    "exceptions_enabled": False,     # allow one-time approvals above these limits, each with its own stated maximum
    "timezone": "UTC",               # defines "today", "this week", "this month"
    # What each resource profile may spend on one assignment (never more than the limits above)
    "resource_economy_usd": DEFAULT_AMOUNTS["economy"],
    "resource_balanced_usd": DEFAULT_AMOUNTS["balanced"],
    "resource_deep_usd": DEFAULT_AMOUNTS["deep"],
    "resource_exceptional_usd": DEFAULT_AMOUNTS["exceptional"],
    # Room for the text of an answer that every estimate plans for; reasoning gets its own on top
    "stage1_max_tokens": 4096,
    "stage2_max_tokens": 2048,
    "stage3_max_tokens": 4096,
    "title_max_tokens": 40,
    "round_max_tokens": 2048,        # extended council: rebuttal / reconsideration answers
    "research_max_tokens": 4096,     # research report, and its independent check
    "flexible_output": True,         # an answer may be longer than planned while approved money is left over
    "research_daily_limit_usd": 5.0, # web research may not take today's research past this
    # Paid consultations by external assistants stay off until the owner sets the first and the last
    "autonomous_per_assignment_usd": 0.0,
    "autonomous_daily_usd": None,    # None: no separate limit per day
    "autonomous_monthly_usd": 0.0,
}

# The operating budget the owner has proposed for this council. The app offers
# to fill it in; it applies only once the owner has reviewed and saved it.
PROPOSED_SPENDING = {
    "confirm_threshold_usd": 5.0, "per_request_limit_usd": 25.0, "daily_limit_usd": 25.0, "monthly_limit_usd": 50.0,
    "research_daily_limit_usd": 25.0, "exceptions_enabled": True,
}
PROPOSED_AUTONOMOUS = {"autonomous_per_assignment_usd": 2.0, "autonomous_daily_usd": None, "autonomous_monthly_usd": 15.0}

_lock = threading.RLock()


def _now() -> str:
    return datetime.utcnow().isoformat()


def _seed() -> Dict[str, Any]:
    config_id = str(uuid.uuid4())
    return {
        "version": SETTINGS_VERSION,
        "active_config_id": config_id,
        "configs": [{
            "id": config_id,
            "name": "Preferred council",
            "council_models": list(COUNCIL_MODELS),
            "chairman_model": CHAIRMAN_MODEL,
            "reasoning": {m: "high" for m in dict.fromkeys([*COUNCIL_MODELS, CHAIRMAN_MODEL])},
            "perspectives": {},
            "profile": None,
            "updated_at": _now(),
        }],
        "perspectives": default_perspectives(),
        "ui": dict(DEFAULT_UI),
        "specialists": dict(DEFAULT_SPECIALISTS),
        "spending": dict(DEFAULT_SPENDING),
    }


def _write(settings: Dict[str, Any]) -> None:
    atomic_write_json(SETTINGS_PATH, settings)


def _upgrade(settings: Dict[str, Any]) -> bool:
    """
    One-time additions for files written by an earlier version. Nothing the
    owner saved is changed: new roles are added, and the updated default
    council is saved next to theirs, not activated. Returns True if changed.
    """
    if settings.get("version", 1) >= SETTINGS_VERSION:
        return False
    if settings.get("ui") is not None:
        settings["ui"].setdefault("default_mode", "council")
    if "perspectives" in settings:
        have = {p["id"] for p in settings["perspectives"]}
        added = {pid for pid, _, _ in ADDED_PERSPECTIVES}
        settings["perspectives"] += [p for p in default_perspectives() if p["id"] in added - have]
    configs = settings.get("configs") or []
    if configs and not any(set(c["council_models"]) == set(COUNCIL_MODELS) for c in configs):
        offered = {**_seed()["configs"][0], "name": "Updated council"}
        configs.append(offered)
        settings["offer"] = {"config_id": offered["id"], "models": list(COUNCIL_MODELS)}
    settings["version"] = SETTINGS_VERSION
    return True


def load() -> Dict[str, Any]:
    with _lock:
        if not os.path.exists(SETTINGS_PATH):
            settings = _seed()
            _write(settings)
            return settings
        with open(SETTINGS_PATH) as f:
            settings = json.load(f)
        if settings.get("version", 1) < SETTINGS_VERSION:
            shutil.copy2(SETTINGS_PATH, f"{SETTINGS_PATH}.v{settings.get('version', 1)}.bak")
            if _upgrade(settings):
                _write(settings)
        settings.setdefault("ui", {})
        settings["specialists"] = {**DEFAULT_SPECIALISTS, **(settings.get("specialists") or {})}
        settings["ui"] = {**DEFAULT_UI, **settings["ui"]}
        settings["spending"] = {**DEFAULT_SPENDING, **(settings.get("spending") or {})}
        if "perspectives" not in settings:
            settings["perspectives"] = default_perspectives()
        for config in settings.get("configs") or []:
            config.setdefault("perspectives", {})
            config.setdefault("profile", None)
        if not settings.get("configs"):
            # Repair without discarding anything: keep a copy of the file as it
            # was, then add the seed council alongside the existing settings.
            shutil.copy2(SETTINGS_PATH, f"{SETTINGS_PATH}.{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}.bak")
            seed = _seed()
            settings["configs"] = seed["configs"]
            settings["active_config_id"] = seed["active_config_id"]
            _write(settings)
        return settings


def get_active_config() -> Dict[str, Any]:
    settings = load()
    for config in settings["configs"]:
        if config["id"] == settings.get("active_config_id"):
            return config
    return settings["configs"][0]


def create_config(data: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        settings = load()
        config = {"id": str(uuid.uuid4()), **data, "updated_at": _now()}
        settings["configs"].append(config)
        _write(settings)
        return config


def update_config(config_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    with _lock:
        settings = load()
        for i, config in enumerate(settings["configs"]):
            if config["id"] == config_id:
                settings["configs"][i] = {"id": config_id, **data, "updated_at": _now()}
                _write(settings)
                return settings["configs"][i]
        return None


def delete_config(config_id: str) -> bool:
    """Delete a configuration. The last remaining one cannot be deleted."""
    with _lock:
        settings = load()
        remaining = [c for c in settings["configs"] if c["id"] != config_id]
        if len(remaining) == len(settings["configs"]) or not remaining:
            return False
        settings["configs"] = remaining
        if settings.get("active_config_id") == config_id:
            settings["active_config_id"] = remaining[0]["id"]
        if (settings.get("offer") or {}).get("config_id") == config_id:
            settings.pop("offer")
        _write(settings)
        return True


def activate_config(config_id: str) -> bool:
    with _lock:
        settings = load()
        if not any(c["id"] == config_id for c in settings["configs"]):
            return False
        settings["active_config_id"] = config_id
        if (settings.get("offer") or {}).get("config_id") == config_id:
            settings.pop("offer")
        _write(settings)
        return True


def dismiss_offer() -> None:
    """Stop suggesting the updated council. The saved council stays available."""
    with _lock:
        settings = load()
        if settings.pop("offer", None):
            _write(settings)


def update_specialists(changes: Dict[str, str]) -> Dict[str, str]:
    with _lock:
        settings = load()
        settings["specialists"] = {**settings["specialists"], **changes}
        _write(settings)
        return settings["specialists"]


def update_ui(prefs: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        settings = load()
        settings["ui"] = {**settings["ui"], **prefs}
        _write(settings)
        return settings["ui"]


def get_spending_limits() -> Dict[str, Any]:
    return load()["spending"]


def resource_amounts() -> Dict[str, float]:
    """What each resource profile may spend on one assignment, before the ordinary limits."""
    limits = get_spending_limits()
    return {p: limits[f"resource_{p}_usd"] for p in RESOURCE_PROFILES}


def update_spending_limits(limits: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        settings = load()
        settings["spending"] = {**settings["spending"], **limits}
        _write(settings)
        return settings["spending"]


def all_models(config: Dict[str, Any]) -> List[str]:
    """Distinct OpenRouter model IDs a council uses."""
    return list(dict.fromkeys(base_model(m) for m in [*config["council_models"], config["chairman_model"]]))


# --- Perspectives -------------------------------------------------------------

def get_perspectives() -> List[Dict[str, Any]]:
    return load()["perspectives"]


def get_perspective(perspective_id: str) -> Optional[Dict[str, Any]]:
    return next((p for p in get_perspectives() if p["id"] == perspective_id), None)


def create_perspective(name: str, instructions: str) -> Dict[str, Any]:
    with _lock:
        settings = load()
        perspective = {"id": str(uuid.uuid4()), "name": name, "instructions": instructions, "builtin": False}
        settings["perspectives"].append(perspective)
        _write(settings)
        return perspective


def update_perspective(perspective_id: str, name: str, instructions: str) -> Optional[Dict[str, Any]]:
    with _lock:
        settings = load()
        for p in settings["perspectives"]:
            if p["id"] == perspective_id:
                p.update(name=name, instructions=instructions)
                _write(settings)
                return p
        return None


def delete_perspective(perspective_id: str) -> Optional[List[str]]:
    """Delete a perspective and unassign it everywhere. Returns affected config names, or None."""
    with _lock:
        settings = load()
        before = len(settings["perspectives"])
        settings["perspectives"] = [p for p in settings["perspectives"] if p["id"] != perspective_id]
        if len(settings["perspectives"]) == before:
            return None
        affected = []
        for config in settings["configs"]:
            assigned = config.get("perspectives") or {}
            kept = {m: pid for m, pid in assigned.items() if pid != perspective_id}
            if kept != assigned:
                config["perspectives"] = kept
                affected.append(config["name"])
        _write(settings)
        return affected


def restore_default_perspectives() -> List[Dict[str, Any]]:
    """Re-add any built-in perspective that was deleted, and reset edited ones."""
    with _lock:
        settings = load()
        defaults = {p["id"]: p for p in default_perspectives()}
        custom = [p for p in settings["perspectives"] if p["id"] not in defaults]
        settings["perspectives"] = [*defaults.values(), *custom]
        _write(settings)
        return settings["perspectives"]


def resolve_perspectives(config: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Snapshot of the perspective assigned to each model in a config: {model: {id, name, instructions}}."""
    library = {p["id"]: p for p in get_perspectives()}
    out = {}
    for model, pid in (config.get("perspectives") or {}).items():
        p = library.get(pid)
        if p:
            out[model] = {"id": p["id"], "name": p["name"], "instructions": p["instructions"]}
    return out
