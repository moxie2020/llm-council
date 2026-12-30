"""Live OpenRouter model catalog: fetch, cache and validate model IDs.

The catalog is the source of truth for whether a model exists. The council
never substitutes one model for another: if a configured model is missing,
callers are told exactly which one so the owner can choose a replacement.
"""

import asyncio
import time
from typing import Any, Dict, Iterable, List, Optional

import httpx

from .config import OPENROUTER_API_KEY, OPENROUTER_MODELS_URL, MODEL_CATALOG_TTL, base_model

_cache: Dict[str, Any] = {"models": None, "by_id": {}, "fetched_at": 0.0, "error": None, "failed_at": 0.0}

# After a failed fetch, wait this long before trying again (unless forced)
RETRY_AFTER_FAILURE = 60
_lock = asyncio.Lock()


def _per_million(value: Any) -> Optional[float]:
    """OpenRouter prices are USD per token as strings; convert to USD per 1M tokens."""
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if price < 0:  # -1 means variable/router pricing
        return None
    return round(price * 1_000_000, 4)


def _per_request(value: Any) -> Optional[float]:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return 0.0 if value in (None, "") else None
    return None if price < 0 else price


def _overrides(pricing: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Conditional prices, reduced to what a cost bound needs: from how many prompt
    tokens they apply ("above", 0 = possibly always, e.g. at certain hours) and
    the prices then in force.
    """
    out = []
    for o in pricing.get("overrides") or []:
        if not isinstance(o, dict):
            continue
        prices = {name: _per_million(o[key]) for name, key in (
            ("prompt", "prompt"), ("completion", "completion"), ("cache_write", "input_cache_write")) if o.get(key) is not None}
        if prices:
            out.append({"above": int(o.get("min_prompt_tokens") or 0), **prices})
    return out


def _efforts(raw: Dict[str, Any], params: List[str]) -> Optional[List[str]]:
    """
    Reasoning effort levels the catalog lists for a model, lowest first.
    None = the catalog doesn't say (see intelligence.supported_efforts).
    """
    info = raw.get("reasoning")
    if not isinstance(info, dict) or "supported_efforts" not in info:
        return None
    levels = info["supported_efforts"]
    if levels is None:  # documented as "every gateway level is accepted"
        return [e for e in EFFORT_ORDER if e != "none" or not info.get("mandatory")]
    return [e for e in EFFORT_ORDER if e in levels]


# Every OpenRouter effort level, weakest first
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _normalize(raw: Dict[str, Any]) -> Dict[str, Any]:
    pricing = raw.get("pricing") or {}
    params = raw.get("supported_parameters") or []
    return {
        "id": raw.get("id"),
        "name": raw.get("name") or raw.get("id"),
        "context_length": raw.get("context_length"),
        "created": raw.get("created"),
        "pricing": {
            "prompt": _per_million(pricing.get("prompt")),
            "completion": _per_million(pricing.get("completion")),
            # Some models bill hidden reasoning at a separate rate
            "internal_reasoning": _per_million(pricing.get("internal_reasoning")),
            # Flat fee per request, in USD (not per token)
            "request": _per_request(pricing.get("request")),
            # Re-read and first-time storage of a cached prompt, where the provider prices them
            "cache_read": _per_million(pricing.get("input_cache_read")),
            "cache_write": _per_million(pricing.get("input_cache_write")),
            # Dearer prices under conditions, usually very long prompts
            "overrides": _overrides(pricing),
        },
        "supports_reasoning": "reasoning" in params or "include_reasoning" in params,
        "efforts": _efforts(raw, params),
        "default_effort": (raw.get("reasoning") or {}).get("default_effort")
        if isinstance(raw.get("reasoning"), dict) else None,
        "supports_tools": "tools" in params,
        "max_output_tokens": (raw.get("top_provider") or {}).get("max_completion_tokens"),
        "input_modalities": (raw.get("architecture") or {}).get("input_modalities") or ["text"],
    }


async def get_catalog(force_refresh: bool = False) -> Dict[str, Any]:
    """Return {'models', 'fetched_at', 'error'}; serves a stale copy if a refresh fails."""
    async with _lock:
        fresh = time.time() - _cache["fetched_at"] < MODEL_CATALOG_TTL
        if _cache["models"] is not None and fresh and not force_refresh:
            return _snapshot()
        recently_failed = time.time() - _cache["failed_at"] < RETRY_AFTER_FAILURE
        if recently_failed and not force_refresh:
            return _snapshot()

        headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}"} if OPENROUTER_API_KEY else {}
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.get(OPENROUTER_MODELS_URL, headers=headers)
                response.raise_for_status()
                data = response.json().get("data", [])
            models = [_normalize(m) for m in data if m.get("id")]
            models.sort(key=lambda m: (m["name"] or "").lower())
            _cache.update(
                models=models,
                by_id={m["id"]: m for m in models},
                fetched_at=time.time(),
                error=None,
                failed_at=0.0,
            )
        except Exception as e:  # keep any previous copy; report the failure
            print(f"Error fetching OpenRouter model catalog: {e}")
            _cache["error"] = f"Could not reach OpenRouter model catalog: {type(e).__name__}"
            _cache["failed_at"] = time.time()
        return _snapshot()


def _snapshot() -> Dict[str, Any]:
    return {
        "models": _cache["models"] or [],
        "fetched_at": _cache["fetched_at"] or None,
        "error": _cache["error"],
        "available": _cache["models"] is not None,
    }


async def check_models(model_ids: Iterable[str]) -> Dict[str, Any]:
    """
    Check model IDs against the live catalog.

    Returns {'verified': bool, 'missing': [...], 'error': str|None}.
    'verified' is False when the catalog could not be loaded at all, in which
    case nothing can be confirmed either way.
    """
    catalog = await get_catalog()
    ids: List[str] = list(dict.fromkeys(base_model(m) for m in model_ids))
    if not catalog["available"]:
        return {"verified": False, "missing": [], "error": catalog["error"]}
    missing = [m for m in ids if m not in _cache["by_id"]]
    return {"verified": True, "missing": missing, "error": None}


def get_model(model_id: str) -> Optional[Dict[str, Any]]:
    """The cached catalog entry for a model, or None."""
    return _cache["by_id"].get(base_model(model_id))


def supports_reasoning(model_id: str) -> Optional[bool]:
    """True/False from the cached catalog, or None if unknown."""
    model = get_model(model_id)
    return None if model is None else model["supports_reasoning"]
