"""Persistent council configurations and UI preferences.

Stored as one JSON file (SETTINGS_PATH) on the same persistent disk as the
conversations. Several named council configurations can be saved; exactly one
is active and is used for every new council run.
"""

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SETTINGS_PATH, COUNCIL_MODELS, CHAIRMAN_MODEL

REASONING_EFFORTS = ("low", "medium", "high")
THEMES = ("system", "light", "dark")
STAGE_DEFAULTS = ("final_only", "all")

DEFAULT_UI = {"theme": "system", "expand_stages": "final_only"}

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
            "updated_at": _now(),
        }],
        "ui": dict(DEFAULT_UI),
        "spending": dict(DEFAULT_SPENDING),
    }


def _write(settings: Dict[str, Any]) -> None:
    Path(SETTINGS_PATH).parent.mkdir(parents=True, exist_ok=True)
    tmp = f"{SETTINGS_PATH}.tmp"
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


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
        if not settings.get("configs"):
            settings = _seed()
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
