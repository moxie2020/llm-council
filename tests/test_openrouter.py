"""The client for paid calls: streaming, busy providers, lost and refused answers, price ceiling, the model that really answered."""

import json

import httpx
import pytest

from backend import config, openrouter, spending
from conftest import PREFERRED, events_of, new_conversation, new_key, set_limits, tool_call

ASTRA, OPUS, NEON = PREFERRED


def run(client, **body):
    conv = new_conversation(client)
    events = events_of(client.post(f"/api/conversations/{conv}/message/stream", json={
        "content": "Is it sound?", "idempotency_key": new_key(), "approved_max_usd": 100, "mode": "single", "single_model": OPUS, **body}))
    return conv, events


def calls_of(client, conv, model=OPUS):
    return [c for r in client.get(f"/api/conversations/{conv}").json()["costs"] for c in r["calls"] if c["model"] == model]


def answer_of(client, conv):
    return client.get(f"/api/conversations/{conv}").json()["messages"][-1]["stage1"][0]


def test_answers_are_streamed_and_put_together(client, provider):
    text = "Ünïcode — line one\n\n" + "word " * 500
    provider.responder = lambda body: text if body["model"] == OPUS else None
    conv, _ = run(client)
    assert all(r["stream"] is True for r in provider.chat_requests(OPUS))
    assert answer_of(client, conv)["response"] == text
    [call] = calls_of(client, conv)
    assert call["category"] == "confirmed" and call["prompt_tokens"] == 120  # usage arrives in the last piece


def test_a_busy_provider_is_asked_once_more_and_only_once(client, provider, monkeypatch):
    waited = []

    async def no_wait(seconds):
        waited.append(seconds)
    monkeypatch.setattr(openrouter.asyncio, "sleep", no_wait)
    provider.behaviour[OPUS] = "busy"
    conv, _ = run(client)
    assert len(provider.chat_requests(OPUS)) == 2 and len(waited) == 1 and answer_of(client, conv)["response"]
    assert len(calls_of(client, conv)) == 1  # one reservation, one record
    provider.turned_away = set()
    provider.requests.clear()
    original = provider.handle

    async def always_busy(request):
        provider.turned_away.discard(OPUS)
        return await original(request)
    provider.handle = always_busy
    conv, events = run(client)
    assert len(provider.chat_requests(OPUS)) == 2
    assert "HTTP 429" in next(e for e in events if e["type"] == "stage1_complete")["failure_reasons"][OPUS]
    assert calls_of(client, conv)[0]["amount_usd"] == 0


def test_a_lost_answer_counts_at_its_worst_case_until_its_real_cost_is_looked_up(client, provider):
    provider.behaviour[OPUS] = "broken"
    conv, events = run(client)
    assert len(provider.chat_requests(OPUS)) == 1  # never sent again
    assert "connection closed" in next(e for e in events if e["type"] == "stage1_complete")["failure_reasons"][OPUS]
    [call] = calls_of(client, conv)
    assert call["category"] == "unconfirmed" and call["amount_usd"] == call["bound_usd"] > 0.01
    assert client.get("/api/spending").json()["unsettled"] == 1

    sent = len(provider.requests)
    first = client.post("/api/spending/reconcile").json()
    assert first["settled"] == 0 and first["not_found"] == 1  # OpenRouter has no record yet: nothing is assumed
    assert calls_of(client, conv)[0]["category"] == "unconfirmed"
    provider.generations = {f"gen-{n}": {"total_cost": 0.0042, "model": OPUS, "native_tokens_completion": 33} for n in range(1, 9)}
    done = client.post("/api/spending/reconcile").json()
    assert done["settled"] == 1 and done["released_usd"] == pytest.approx(call["bound_usd"] - 0.0042, abs=1e-5)
    [call] = calls_of(client, conv)
    assert call["category"] == "confirmed" and call["amount_usd"] == 0.0042
    # Compared with OpenRouter's own totals, and nothing was sent to a model for it
    assert done["provider"] == {"day": 0.5, "month": 3.0} and done["ledger"]["day"] > 0 and len(provider.requests) == sent
    assert client.get("/api/spending").json()["unsettled"] == 0


def test_a_refusal_is_reported_as_one_and_not_shown_as_an_opinion(client, provider):
    provider.behaviour[OPUS] = "refusal"
    conv, events = run(client, mode="council", single_model=None)
    done = next(e for e in events if e["type"] == "stage1_complete")
    assert done["failed_models"] == [OPUS] and "declined by the model's safety filter" in done["failure_reasons"][OPUS]
    assert OPUS not in {a["model"] for a in done["data"]}


def test_an_answer_by_another_model_is_never_passed_off_as_the_one_asked(client, provider):
    provider.behaviour[OPUS] = "other_model"
    conv, _ = run(client)
    assert answer_of(client, conv)["served_model"] == "other/model-1"
    assert "answered by other/model-1, not by the model asked" in calls_of(client, conv)[0]["error"]


@pytest.mark.parametrize("asked,served,other", [
    (OPUS, "anthropic/claude-opus-5.6-20260915", False), (OPUS, "anthropic/claude-5.6-opus-20260915", False), (f"{OPUS}#2", OPUS, False),
    (NEON, "google/gemini-4-neon-001", False), (OPUS, "anthropic/claude-sonnet-5.6", True), (OPUS, "anthropic/claude-opus-5.5", True), (OPUS, None, False)])
def test_dated_and_reordered_names_are_the_same_model(asked, served, other):
    assert openrouter.served_other(asked, served) is other


def test_every_call_carries_a_price_ceiling_and_the_privacy_choice(client, provider, monkeypatch):
    monkeypatch.setattr(openrouter, "OPENROUTER_DATA_COLLECTION", "deny")
    run(client)
    for r in provider.requests:
        ceiling = {k: float(v) for k, v in r["provider"]["max_price"].items()}
        listed = {OPUS: (3.0, 15.0), config.TITLE_MODEL: (0.1, 0.4)}[r["model"]]  # per million tokens in this catalogue
        assert listed[0] <= ceiling["prompt"] <= 1.11 * listed[0] and listed[1] <= ceiling["completion"] <= 1.11 * listed[1]
        assert r["provider"]["data_collection"] == "deny"


def test_reasoning_goes_back_exactly_as_received_and_unsigned_text_stays_out(client, provider):
    """Claude and Gemini refuse a conversation whose reasoning blocks were changed."""
    signed = {"type": "reasoning.text", "format": "anthropic-claude-v1", "text": "Let me look at the price first.", "signature": "c2ln"}
    unsigned = {"type": "reasoning.text", "format": "anthropic-claude-v1", "text": "draft"}
    sealed = {"type": "reasoning.encrypted", "format": "google-gemini-v1", "data": "b3BhcXVl", "id": "r1"}

    def respond(body):
        if body.get("tools") and body.get("tool_choice") != "none" and body["model"] == OPUS and len(body["messages"]) == 2:
            return {"content": "", "tool_calls": [tool_call("search_web", query="price")], "reasoning_details": [signed, sealed, unsigned]}
        return None
    provider.responder = respond
    run(client, web=True, investigation="quick")
    second = provider.chat_requests(OPUS)[1]["messages"]
    assert [{k: v for k, v in d.items() if k != "index"} for d in second[2]["reasoning_details"]] == [signed, sealed]
    assert second[2]["tool_calls"][0]["function"] == {"name": "search_web", "arguments": json.dumps({"query": "price"})}
    first = provider.chat_requests(OPUS)[0]
    assert second[:2] == first["messages"]  # only ever added to, so earlier steps can be read from the provider's cache
    assert first["session_id"] == provider.chat_requests(OPUS)[1]["session_id"] and first["cache_control"] == {"type": "ephemeral"}


def test_half_a_request_for_lookups_is_not_taken_for_an_answer(client, provider):
    provider.responder = lambda body: {"content": "Let me check.", "tool_calls": [tool_call("search_web", query="x")]} if body.get("tools") and body[
        "model"] == OPUS else None
    provider.behaviour[OPUS] = "truncated"
    conv, events = run(client, web=True, investigation="quick")
    assert "asking for lookups" in next(e for e in events if e["type"] == "stage1_complete")["failure_reasons"][OPUS]


def test_waiting_is_limited_and_a_silent_stream_is_given_up(client, provider, monkeypatch):
    monkeypatch.setattr(openrouter, "timeout_for", lambda *_: 0.0)
    monkeypatch.setattr(openrouter, "SLOWEST_TOKENS_PER_S", 1e9)
    real = openrouter.asyncio.wait_for
    monkeypatch.setattr(openrouter.asyncio, "wait_for", lambda awaitable, limit: real(awaitable, 0.05 if limit < 121 else limit))
    provider.behaviour[OPUS] = "hang"
    conv, events = run(client)
    assert "no complete answer within" in next(e for e in events if e["type"] == "stage1_complete")["failure_reasons"][OPUS]
    assert calls_of(client, conv)[0]["category"] == "unconfirmed"


def test_an_own_provider_key_counts_what_that_provider_bills(client, provider):
    tracker_cost = {}
    original = spending.RunTracker.finish_call

    def spy(self, call, status, usage=None, **kw):
        if usage and kw.get("served_model", "").startswith(OPUS):
            usage = {**usage, "cost": 0.001, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.02}}
        tracker_cost[kw.get("served_model")] = original(self, call, status, usage=usage, **kw)
        return tracker_cost[kw.get("served_model")]
    spending.RunTracker.finish_call = spy
    try:
        conv, _ = run(client)
    finally:
        spending.RunTracker.finish_call = original
    assert calls_of(client, conv)[0]["amount_usd"] == pytest.approx(0.021)


def test_malformed_streams_do_not_crash_the_run(client, provider):
    original = provider.handle

    async def garbled(request):
        if request.url.path.endswith("/chat/completions") and json.loads(request.content)["model"] == OPUS:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: {not json\n\n")
        return await original(request)
    provider.handle = garbled
    conv, events = run(client)
    assert next(e for e in events if e["type"] == "stage1_complete")["failed_models"] == [OPUS]
    assert calls_of(client, conv)[0]["category"] == "unconfirmed"


def test_limits_stay_as_they_were(client):
    """The proposed budget is only offered. Nothing in this version raises a live limit or lets an assistant spend."""
    limits = client.get("/api/settings").json()["spending"]
    assert (limits["confirm_threshold_usd"], limits["per_request_limit_usd"], limits["daily_limit_usd"], limits["monthly_limit_usd"]) == (1, 5, 5, 25)
    assert limits["autonomous_per_assignment_usd"] == limits["autonomous_monthly_usd"] == 0 and limits["exceptions_enabled"] is False
    proposed = client.get("/api/spending").json()["proposed"]
    assert (proposed["limits"]["monthly_limit_usd"], proposed["limits"]["daily_limit_usd"], proposed["limits"]["per_request_limit_usd"],
            proposed["limits"]["confirm_threshold_usd"]) == (50, 25, 25, 5)
    assert (proposed["autonomous"]["autonomous_per_assignment_usd"], proposed["autonomous"]["autonomous_monthly_usd"]) == (2, 15)
    # The owner can enter it as it stands
    set_limits(client, **proposed["limits"], **proposed["autonomous"])
