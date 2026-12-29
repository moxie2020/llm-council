"""OpenRouter API client for making LLM requests.

Every request is a paid call, so each one must belong to a council run with a
spending reservation (see spending.RunTracker). Requests are never retried
automatically, and every request carries a max_tokens output cap.
"""

import asyncio
import json
from typing import Any, Dict, List, Optional

import httpx

from .config import OPENROUTER_API_KEY, OPENROUTER_API_URL, WEB_SEARCH_ENGINE, base_model
from .intelligence import timeout_for
from .run_context import current_run, with_project_context

# Results returned per web search. Also what the cost bound assumes.
SEARCH_RESULTS = 5


def web_search_fields(searches: int) -> Dict[str, Any]:
    """
    Request fields that let the model search the web at most `searches` times.
    The engine is named explicitly so the price per search is known, and the
    tool-call cap is enforced by OpenRouter as well as assumed by our bound.
    """
    return {
        "tools": [{
            "type": "openrouter:web_search",
            "parameters": {
                "engine": WEB_SEARCH_ENGINE, "max_results": SEARCH_RESULTS,
                "max_total_results": SEARCH_RESULTS * searches, "max_uses": searches,
            },
        }],
        "max_tool_calls": searches,
    }


def _error_text(response: httpx.Response) -> str:
    """HTTP status plus the provider's own explanation, shortened."""
    try:
        error = response.json().get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
    except Exception:
        message = None
    message = " ".join(str(message).split())[:240] if message else ""
    return f"HTTP {response.status_code}" + (f": {message}" if message else "")


def _citations(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Distinct web sources the search tool attached to a reply."""
    out: Dict[str, Dict[str, Any]] = {}
    for a in message.get("annotations") or []:
        c = a.get("url_citation") if isinstance(a, dict) else None
        if isinstance(c, dict) and isinstance(c.get("url"), str):
            out.setdefault(c["url"], {"url": c["url"][:2000], "title": str(c.get("title") or "")[:300]})
    return list(out.values())


def json_tokens(value: Any) -> int:
    """Generous token count for structured parts of a request."""
    return len(json.dumps(value)) // 3 + 1


async def query_model(
    model: str,
    messages: List[Dict[str, Any]],
    timeout: Optional[float] = None,
    reasoning: Optional[Dict[str, Any]] = None,
    stage: str = "stage1",
    searches: int = 0,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: str = "auto",
) -> Optional[Dict[str, Any]]:
    """
    Query a single model via OpenRouter API.

    Args:
        model: Council member: an OpenRouter model ID, optionally with a seat suffix ("#2")
        messages: List of message dicts with 'role' and 'content'
        timeout: Request timeout in seconds (default: scaled to the reasoning effort)
        reasoning: Optional OpenRouter `reasoning` parameter, e.g. {"effort": "high"}
        stage: Which council stage this call belongs to (for cost caps and records)
        searches: Web searches the model may make (0 = no web access)
        tools: Functions the model may ask the server to run (see investigate.py). A reply
            that only asks for lookups is then a success: see 'tool_calls'

    Returns:
        Response dict with 'content', 'reasoning_details', 'citations' and
        'truncated' (cut off at the output cap), 'tool_calls' and 'counted_usd'
        (what the call used of the reservation), or None if failed
    """
    tracker = current_run.get()
    if tracker is None:
        # No reservation means no cost bound: refuse rather than spend blind.
        print(f"Refusing untracked paid request to {model}: no spending reservation")
        return None

    # Project context is added before the cost bound is computed from the messages
    messages = with_project_context(messages, stage)
    effort = (reasoning or {}).get("effort")
    call = tracker.begin_call(model, stage, messages, effort=effort, searches=searches,
                              extra_tokens=json_tokens(tools) if tools else 0)
    if call is None:
        return None
    if timeout is None:
        timeout = timeout_for(effort, searches)

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": base_model(model),
        "messages": messages,
        "max_tokens": call.max_tokens,
        # Ask OpenRouter to report the actual cost of this request
        "usage": {"include": True},
    }
    if reasoning:
        payload["reasoning"] = reasoning
    if searches:
        payload.update(web_search_fields(searches))
    if tools:
        payload.update(tools=tools, tool_choice=tool_choice)

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                OPENROUTER_API_URL,
                headers=headers,
                json=payload
            )
    except asyncio.CancelledError:
        tracker.finish_call(call, "unknown", error="cancelled while in flight")
        raise
    except Exception as e:
        # Timeouts and dropped connections: the provider may still bill
        print(f"Error querying model {model}: {e}")
        tracker.finish_call(call, "unknown", error=f"{type(e).__name__}")
        return None

    if response.status_code >= 400:
        # 4xx (except timeout/conflict) means the request was refused before
        # generation; 5xx and others leave the outcome unknown.
        refused = 400 <= response.status_code < 500 and response.status_code not in (408, 409)
        reason = _error_text(response)
        print(f"Error querying model {model}: {reason}")
        tracker.finish_call(
            call, "rejected" if refused else "unknown",
            http_status=response.status_code, error=reason,
        )
        return None

    try:
        data = response.json()
    except Exception as e:
        print(f"Error querying model {model}: unreadable response ({e})")
        tracker.finish_call(call, "unknown", http_status=response.status_code, error="unreadable response")
        return None

    usage = data.get("usage") if isinstance(data, dict) else None
    try:
        message = data['choices'][0]['message']
        content = message.get('content')
    except (KeyError, IndexError, TypeError, AttributeError):
        # e.g. an error object returned with HTTP 200
        print(f"Error querying model {model}: no choices in response")
        tracker.finish_call(
            call, "ok" if usage else "unknown", usage=usage,
            http_status=response.status_code, error=f"no choices in response ({_error_text(response)})",
            generation_id=data.get("id") if isinstance(data, dict) else None,
        )
        return None

    truncated = data['choices'][0].get('finish_reason') == 'length'
    tool_calls = [c for c in message.get("tool_calls") or [] if isinstance(c, dict) and c.get("function")] if tools else []
    empty = not (isinstance(content, str) and content.strip()) and not (tool_calls and not truncated)
    problem = None
    if empty:
        # Billed, but there is nothing to use: typically reasoning took the whole output cap
        problem = "no answer text returned" + (" (output cap used up by reasoning)" if truncated else "")
    elif truncated:
        problem = "answer cut off at the output cap"
    counted = tracker.finish_call(
        call, "ok", usage=usage, http_status=response.status_code, generation_id=data.get("id"), error=problem,
    )
    if empty:
        return None
    return {
        'content': content,
        'tool_calls': [] if truncated else tool_calls,
        'counted_usd': counted,
        'reasoning_details': message.get('reasoning_details'),
        'citations': _citations(message),
        'truncated': truncated,
    }
