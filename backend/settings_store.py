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
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SETTINGS_PATH, COUNCIL_MODELS, CHAIRMAN_MODEL
from .durable import atomic_write_json

REASONING_EFFORTS = ("low", "medium", "high")
THEMES = ("system", "light", "dark")
STAGE_DEFAULTS = ("final_only", "all")

MODES = ("single", "comparison", "council", "extended")

DEFAULT_UI = {"theme": "system", "expand_stages": "final_only", "default_mode": "council"}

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


def default_perspectives() -> List[Dict[str, Any]]:
    return [
        {"id": pid, "name": name, "instructions": text, "builtin": True}
        for pid, name, text in DEFAULT_PERSPECTIVES
    ]

# Spending protection defaults (all editable in the Spending dashboard)
DEFAULT_SPENDING = {
    "confirm_threshold_usd": 1.0,    # runs estimated above this need explicit approval
    "per_request_limit_usd": 5.0,    # hard cap for a single council run
    "daily_limit_usd": 5.0,
    "monthly_limit_usd": 25.0,
    "always_confirm": False,         # review the estimate before every run
    "timezone": "UTC",               # defines "today", "this week", "this month"
    "stage1_max_tokens": 4096,       # output token caps sent as max_tokens
    "stage2_max_tokens": 2048,
    "stage3_max_tokens": 4096,
    "title_max_tokens": 40,
    "round_max_tokens": 2048,        # extended council: rebuttal / reconsideration answers
}

_lock = threading.RLock()


def _now() -> str:
    return datetime.utcnow().isoformat()


def _seed() -> Dict[str, Any]:
    config_id = str(uuid.uuid4())
    return {
        "version": 1,
        "active_config_id": config_id,
        "configs": [{
            "id": config_id,
            "name": "Preferred council",
            "council_models": list(COUNCIL_MODELS),
            "chairman_model": CHAIRMAN_MODEL,
            "reasoning": {},
            "perspectives": {},
            "updated_at": _now(),
        }],
        "perspectives": default_perspectives(),
        "ui": dict(DEFAULT_UI),
        "spending": dict(DEFAULT_SPENDING),
    }


def _write(settings: Dict[str, Any]) -> None:
    atomic_write_json(SETTINGS_PATH, settings)


def load() -> Dict[str, Any]:
    with _lock:
        if not os.path.exists(SETTINGS_PATH):
            settings = _seed()
            _write(settings)
            return settings
        with open(SETTINGS_PATH) as f:
            settings = json.load(f)
        settings.setdefault("ui", {})
        settings["ui"] = {**DEFAULT_UI, **settings["ui"]}
        settings["spending"] = {**DEFAULT_SPENDING, **(settings.get("spending") or {})}
        if "perspectives" not in settings:
            settings["perspectives"] = default_perspectives()
        for config in settings.get("configs") or []:
            config.setdefault("perspectives", {})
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
        _write(settings)
        return True


def activate_config(config_id: str) -> bool:
    with _lock:
        settings = load()
        if not any(c["id"] == config_id for c in settings["configs"]):
            return False
        settings["active_config_id"] = config_id
        _write(settings)
        return True


def update_ui(prefs: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        settings = load()
        settings["ui"] = {**settings["ui"], **prefs}
        _write(settings)
        return settings["ui"]


def get_spending_limits() -> Dict[str, Any]:
    return load()["spending"]


def update_spending_limits(limits: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        settings = load()
        settings["spending"] = {**settings["spending"], **limits}
        _write(settings)
        return settings["spending"]


def reasoning_params(config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Map model ID -> OpenRouter `reasoning` request parameter, for models with a setting."""
    return {
        model: {"effort": effort}
        for model, effort in (config.get("reasoning") or {}).items()
        if effort in REASONING_EFFORTS
    }


def all_models(config: Dict[str, Any]) -> List[str]:
    return list(dict.fromkeys([*config["council_models"], config["chairman_model"]]))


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
