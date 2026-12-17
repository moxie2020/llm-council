"""OpenRouter API client for making LLM requests.

Every request is a paid call, so each one must belong to a council run with a
spending reservation (see spending.RunTracker). Requests are never retried
automatically, and every request carries a max_tokens output cap.
"""

import asyncio
import httpx
from typing import List, Dict, Any, Optional
from .config import OPENROUTER_API_KEY, OPENROUTER_API_URL
from .run_context import current_run, with_project_context


async def query_model(
    model: str,
    messages: List[Dict[str, str]],
    timeout: float = 120.0,
    reasoning: Optional[Dict[str, Any]] = None,
    stage: str = "stage1"
) -> Optional[Dict[str, Any]]:
    """
    Query a single model via OpenRouter API.

    Args:
        model: OpenRouter model identifier (e.g., "openai/gpt-4o")
        messages: List of message dicts with 'role' and 'content'
        timeout: Request timeout in seconds
        reasoning: Optional OpenRouter `reasoning` parameter, e.g. {"effort": "high"}
        stage: Which council stage this call belongs to (for cost caps and records)

    Returns:
        Response dict with 'content' and optional 'reasoning_details', or None if failed
    """
    tracker = current_run.get()
    if tracker is None:
        # No reservation means no cost bound: refuse rather than spend blind.
        print(f"Refusing untracked paid request to {model}: no spending reservation")
        return None

    # Project context is added before the cost bound is computed from the messages
    messages = with_project_context(messages, stage)
    call = tracker.begin_call(model, stage, messages)
    if call is None:
        return None

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": call.max_tokens,
        # Ask OpenRouter to report the actual cost of this request
        "usage": {"include": True},
    }
    if reasoning:
        payload["reasoning"] = reasoning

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
        print(f"Error querying model {model}: HTTP {response.status_code}")
        tracker.finish_call(
            call, "rejected" if refused else "unknown",
            http_status=response.status_code, error=f"HTTP {response.status_code}",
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
    except (KeyError, IndexError, TypeError):
        # e.g. an error object returned with HTTP 200
        print(f"Error querying model {model}: no choices in response")
        tracker.finish_call(
            call, "ok" if usage else "unknown", usage=usage,
            http_status=response.status_code, error="no choices in response",
            generation_id=data.get("id") if isinstance(data, dict) else None,
        )
        return None

    tracker.finish_call(
        call, "ok", usage=usage, http_status=response.status_code, generation_id=data.get("id"),
    )
    return {
        'content': message.get('content'),
        'reasoning_details': message.get('reasoning_details')
    }


async def query_models_parallel(
    models: List[str],
    messages: List[Dict[str, str]],
    reasoning_by_model: Optional[Dict[str, Dict[str, Any]]] = None,
    stage: str = "stage1"
) -> Dict[str, Optional[Dict[str, Any]]]:
    """
    Query multiple models in parallel.

    Args:
        models: List of OpenRouter model identifiers
        messages: List of message dicts to send to each model
        reasoning_by_model: Optional per-model OpenRouter `reasoning` parameters
        stage: Which council stage these calls belong to

    Returns:
        Dict mapping model identifier to response dict (or None if failed)
    """
    reasoning_by_model = reasoning_by_model or {}
    tasks = [
        query_model(model, messages, reasoning=reasoning_by_model.get(model), stage=stage)
        for model in models
    ]

    # Wait for all to complete
    responses = await asyncio.gather(*tasks)

    # Map models to their responses
    return {model: response for model, response in zip(models, responses)}
