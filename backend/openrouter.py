"""OpenRouter API client for making LLM requests.

Every request is a paid call, so each one must belong to a run with a spending
reservation (see spending.RunTracker), and carries an output limit and a price
ceiling. A request that failed or was lost is never sent again; only one the
provider turned away because it was busy (HTTP 429) is, once, inside the same
reservation.

Answers are streamed. A model may think for many minutes, and a silent
connection would be cut on the way; and the request's id is then known from the
start, so the real cost of a lost answer can still be looked up.
"""

import asyncio
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from . import safety
from .config import OPENROUTER_API_KEY, OPENROUTER_API_URL, OPENROUTER_DATA_COLLECTION, OPENROUTER_PRICE_CEILING, WEB_SEARCH_ENGINE, base_model
from .intelligence import timeout_for
from .run_context import current_run, with_project_context

# Results returned per web search, and the most text of each. Also what the cost bound assumes.
SEARCH_RESULTS = 5
SEARCH_RESULT_CHARS = 6000

IDLE_SECONDS = 300.0       # a stream sends signs of life; silence this long means the connection is dead
SLOWEST_TOKENS_PER_S = 20  # for the overall time limit of a long answer
BUSY_WAIT_SECONDS = 60.0   # longest wait before asking once more after "too many requests"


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
                "engine": WEB_SEARCH_ENGINE, "max_results": SEARCH_RESULTS, "max_characters": SEARCH_RESULT_CHARS,
                "max_total_results": SEARCH_RESULTS * searches, "max_uses": searches,
            },
        }],
        "max_tool_calls": searches,
    }


def _provider_fields(price: Dict[str, Any], input_tokens: int) -> Dict[str, Any]:
    """Routing rules: no provider dearer than the estimate allows for, and the owner's privacy choice."""
    from .estimates import PROVIDER_PRICE_MARGIN, rates  # estimates imports this module

    fields: Dict[str, Any] = {}
    rate_in, rate_out = rates(price, input_tokens)
    if OPENROUTER_PRICE_CEILING and rate_in > 0 and rate_out > 0:
        fields["max_price"] = {"prompt": f"{rate_in * PROVIDER_PRICE_MARGIN:.6g}", "completion": f"{rate_out * PROVIDER_PRICE_MARGIN:.6g}"}
    if OPENROUTER_DATA_COLLECTION in ("allow", "deny"):
        fields["data_collection"] = OPENROUTER_DATA_COLLECTION
    return {"provider": fields} if fields else {}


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
    """Distinct web sources the search tool attached to a reply, with the passages it returned."""
    out: Dict[str, Dict[str, Any]] = {}
    for a in message.get("annotations") or []:
        c = (a.get("url_citation") or a.get("web_search_citation")) if isinstance(a, dict) else None
        if isinstance(c, dict) and isinstance(c.get("url"), str):
            found = out.setdefault(c["url"], {"url": c["url"][:2000], "title": str(c.get("title") or "")[:300], "text": ""})
            passage = str(c.get("content") or c.get("cited_text") or "").strip()
            if passage and passage not in found["text"]:
                found["text"] = f"{found['text']}\n[...]\n{passage}" if found["text"] else passage
    return list(out.values())


def json_tokens(value: Any) -> int:
    """Generous token count for structured parts of a request."""
    return len(json.dumps(value)) // 3 + 1


def _words(model_id: str) -> set:
    return set(re.findall(r"[a-z]+|\d+(?:\.\d+)?", model_id.split("/")[-1].lower()))


def served_other(asked: str, served: Optional[str]) -> bool:
    """Whether another model answered than the one asked. Providers report dated or reordered names for the same model."""
    return bool(served) and not _words(base_model(asked)) <= _words(served)


def replayable(details: Any) -> Optional[List[Dict[str, Any]]]:
    """
    Reasoning that can be handed back in the next step of a conversation.
    Claude and Gemini reject unsigned reasoning text; OpenRouter's own client
    leaves it out for that reason.
    """
    if not isinstance(details, list):
        return None
    signed = ("anthropic-claude-v1", "google-gemini-v1")
    return [d for d in details if not (
        d.get("type") == "reasoning.text" and (d.get("format") or signed[0]) in signed and not d.get("signature"))] or None


# The connection was never made, so there is nothing a provider could bill
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)


class _Broken(Exception):
    """The answer ended before it was complete."""


async def _read_stream(response: httpx.Response, on_id: Callable[[str], None]) -> Dict[str, Any]:
    """Put a streamed answer together, in the shape of an unstreamed one."""
    message: Dict[str, Any] = {"content": "", "refusal": "", "annotations": [], "reasoning_details": [], "tool_calls": []}
    data: Dict[str, Any] = {"choices": [{"message": message, "finish_reason": None}]}
    complete = False
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue  # blank lines and ": OPENROUTER PROCESSING" signs of life
        text = line[5:].strip()
        if text == "[DONE]":
            complete = True
            break
        chunk = json.loads(text)
        if chunk.get("id") and "id" not in data:
            on_id(chunk["id"])
        data.update({k: chunk[k] for k in ("id", "model", "provider", "usage") if chunk.get(k)})
        if chunk.get("error"):
            data["error"] = chunk["error"]
        for choice in chunk.get("choices") or []:
            data["choices"][0]["finish_reason"] = choice.get("finish_reason") or data["choices"][0]["finish_reason"]
            delta = choice.get("delta") or {}
            message["content"] += delta.get("content") or ""
            message["refusal"] += delta.get("refusal") or ""
            message["annotations"] += delta.get("annotations") or []
            for d in delta.get("reasoning_details") or []:
                _add_reasoning(message["reasoning_details"], d)
            for c in delta.get("tool_calls") or []:
                _add_tool_call(message["tool_calls"], c)
    if not complete and data["choices"][0]["finish_reason"] is None and "error" not in data:
        raise _Broken("the connection closed before the answer was complete")
    return data


def _add_reasoning(details: List[Dict[str, Any]], new: Dict[str, Any]) -> None:
    """Pieces of the same block are joined, as OpenRouter's own client does; everything else is kept as it came."""
    last = details[-1] if details else {}
    for kind, field in (("reasoning.text", "text"), ("reasoning.summary", "summary")):
        if new.get("type") == kind == last.get("type") and new.get("index") == last.get("index"):
            last[field] = (last.get(field) or "") + (new.get(field) or "")
            for key in ("signature", "format", "id"):
                if new.get(key) and not last.get(key):
                    last[key] = new[key]
            return
    details.append(dict(new))


def _add_tool_call(calls: List[Dict[str, Any]], new: Dict[str, Any]) -> None:
    at = new.get("index", max(0, len(calls) - 1))
    while len(calls) <= at:
        calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    call, function = calls[at], new.get("function") or {}
    call["id"] = call["id"] or new.get("id") or f"call_{at}"
    call["function"]["name"] = call["function"]["name"] or function.get("name") or ""
    call["function"]["arguments"] += function.get("arguments") or ""


async def _send(payload: Dict[str, Any], on_id: Callable[[str], None]) -> Tuple[httpx.Response, Optional[Dict[str, Any]]]:
    """One HTTP exchange: the response, read completely, and the answer if it was streamed."""
    headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(IDLE_SECONDS, connect=30.0)) as client:
        async with client.stream("POST", OPENROUTER_API_URL, headers=headers, json=payload) as response:
            if response.headers.get("x-generation-id"):
                on_id(response.headers["x-generation-id"])
            if response.status_code < 400 and "event-stream" in response.headers.get("content-type", ""):
                return response, await _read_stream(response, on_id)
            await response.aread()
            return response, None


def _busy_wait(response: httpx.Response) -> float:
    try:
        return min(BUSY_WAIT_SECONDS, max(1.0, float(response.headers.get("retry-after") or 5.0)))
    except ValueError:
        return 5.0


async def query_model(
    model: str,
    messages: List[Dict[str, Any]],
    timeout: Optional[float] = None,
    reasoning: Optional[Dict[str, Any]] = None,
    stage: str = "stage1",
    searches: int = 0,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: str = "auto",
    session: Optional[str] = None,
    keep_usd: Optional[float] = None,
    most_tokens: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """
    Query a single model via OpenRouter API.

    Args:
        model: Council member: an OpenRouter model ID, optionally with a seat suffix ("#2")
        messages: List of message dicts with 'role' and 'content'
        timeout: Overall time limit in seconds (default: scaled to the effort and the output limit)
        reasoning: Optional OpenRouter `reasoning` parameter, e.g. {"effort": "high"}
        stage: Which stage this call belongs to (for output limits and records)
        searches: Web searches the model may make (0 = no web access)
        tools: Functions the model may ask the server to run (see investigate.py). A reply
            that only asks for lookups is then a success: see 'tool_calls'
        session: Names a conversation that is sent again and again with more added, so
            the provider can re-read what it already has at a lower price
        keep_usd: Money of the model's own share this call must leave for the calls after it
        most_tokens: The longest output `keep_usd` allows for

    Returns:
        Response dict with 'content', 'reasoning_details', 'citations',
        'truncated' (cut off at the output limit), 'tool_calls', 'counted_usd'
        (what the call used of the reservation) and 'served_model' (only if
        another model answered than the one asked), or None if failed
    """
    from .estimates import uses_cache

    tracker = current_run.get()
    if tracker is None:
        # No reservation means no cost bound: refuse rather than spend blind.
        print(f"Refusing untracked paid request to {model}: no spending reservation")
        return None

    # Project context is added before the cost bound is computed from the messages
    messages = with_project_context(messages, stage)
    effort = (reasoning or {}).get("effort")
    cached = bool(session) and uses_cache(model)
    call = tracker.begin_call(model, stage, messages, effort=effort, searches=searches,
                              extra_tokens=json_tokens(tools) if tools else 0, cached=cached, keep_usd=keep_usd, most_tokens=most_tokens)
    if call is None:
        return None
    if timeout is None:
        timeout = max(timeout_for(effort, searches), 120.0 + call.max_tokens / SLOWEST_TOKENS_PER_S)

    payload = {
        "model": base_model(model),
        "messages": messages,
        "max_tokens": call.max_tokens,
        # Search results are only documented for answers that arrive in one piece
        "stream": not searches,
        # Ask OpenRouter to report the actual cost of this request
        "usage": {"include": True},
        **_provider_fields(call.price, call.input_tokens),
    }
    if reasoning:
        payload["reasoning"] = reasoning
    if searches:
        payload.update(web_search_fields(searches))
    if tools:
        payload.update(tools=tools, tool_choice=tool_choice)
    if session:
        payload["session_id"] = session[:256]
    if cached:
        payload["cache_control"] = {"type": "ephemeral"}

    seen: List[str] = []

    def on_id(generation_id: str) -> None:
        if not seen:
            seen.append(generation_id)
            tracker.note_generation(call, generation_id)

    try:
        response, data = await asyncio.wait_for(_send(payload, on_id), timeout)
        if response.status_code == 429:  # turned away unread, not a failed answer
            await asyncio.sleep(_busy_wait(response))
            if seen:  # the id of the refusal must not stand for the second request
                seen.clear()
                tracker.note_generation(call, None)
            response, data = await asyncio.wait_for(_send(payload, on_id), timeout)
    except NOT_SENT as e:
        print(f"Error querying model {model}: no connection to OpenRouter ({type(e).__name__})")
        tracker.finish_call(call, "rejected", error=f"no connection to OpenRouter ({type(e).__name__}); nothing was sent")
        return None
    except asyncio.CancelledError:
        tracker.finish_call(call, "unknown", error="cancelled while in flight")
        raise
    except Exception as e:
        # Timeouts and dropped connections: the provider may still bill
        reason = (f"no complete answer within {timeout / 60:.0f} minutes" if isinstance(e, (asyncio.TimeoutError, TimeoutError))
                  else str(e) if isinstance(e, _Broken) else type(e).__name__)
        print(f"Error querying model {model}: {reason}")
        tracker.finish_call(call, "unknown", error=reason)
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

    if data is None:
        try:
            data = response.json()
        except Exception as e:
            print(f"Error querying model {model}: unreadable response ({e})")
            tracker.finish_call(call, "unknown", http_status=response.status_code, error="unreadable response")
            return None

    data = safety.whole(data) if isinstance(data, dict) else {}
    usage, served = data.get("usage"), data.get("model")
    record = {"usage": usage, "http_status": response.status_code, "generation_id": data.get("id"),
              "served_model": served, "provider": data.get("provider")}
    try:
        choice = data["choices"][0]
        message = choice["message"]
        content, finish = message.get("content"), choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        choice = message = content = finish = None
    if message is None or data.get("error") or finish == "error":
        # e.g. an error object returned with HTTP 200, or an answer that broke off with one
        error = data.get("error")
        detail = " ".join(str(error.get("message") if isinstance(error, dict) else error or "").split())[:240]
        reason = "the provider reported an error" + (f": {detail}" if detail else "")
        print(f"Error querying model {model}: {reason}")
        tracker.finish_call(call, "ok" if usage else "unknown", error=reason, **record)
        return None
    if finish == "content_filter" or (message.get("refusal") and not (content or "").strip()):
        # Billed or not, there is no answer. Saying so beats showing a fragment as an opinion
        why = " ".join(str(message.get("refusal") or "").split())[:200]
        tracker.finish_call(call, "ok" if usage else "unknown", error="declined by the model's safety filter" + (f": {why}" if why else ""), **record)
        return None

    truncated = finish == "length"
    citations = _citations(message)
    tool_calls = [c for c in message.get("tool_calls") or [] if isinstance(c, dict) and c.get("function")] if tools else []
    cut_request = truncated and bool(tool_calls)  # half a request for lookups: neither usable nor an answer
    empty = cut_request or not ((isinstance(content, str) and content.strip()) or tool_calls or (stage == "search" and citations))
    problem = None
    if cut_request:
        problem = "cut off at the output limit while asking for lookups"
    elif empty:
        # Billed, but there is nothing to use: typically reasoning took the whole output limit
        problem = "no answer text returned" + (" (output limit used up by reasoning)" if truncated else "")
    elif truncated and stage != "search":
        problem = "answer cut off at the output limit"
    other = served_other(model, served)
    if other:
        problem = "; ".join(p for p in (problem, f"answered by {served}, not by the model asked") if p)
    counted = tracker.finish_call(call, "ok", error=problem, **record)
    if empty:
        return None
    return {
        'content': content or '',
        'tool_calls': tool_calls,
        'counted_usd': counted,
        'reasoning_details': replayable(message.get('reasoning_details')),
        'citations': citations,
        'truncated': truncated,
        **({'served_model': served} if other else {}),
    }
