"""Spending controls: estimates, confirmation, limits, cost records, failure modes, concurrency."""

import asyncio
import threading

import httpx
import pytest

from backend import main, openrouter, planning, runs, spending, settings_store
from backend.config import TITLE_MODEL
from backend.run_context import current_run

from conftest import (
    DEFAULT_CATALOG, PREFERRED, RealAsyncClient, catalog_entry, events_of, new_conversation, new_key,
    set_catalog, set_limits, submit,
)


def estimate(client, conv_id, content="What should I do?"):
    r = client.post(f"/api/conversations/{conv_id}/estimate", json={"content": content})
    assert r.status_code == 200, r.text
    return r.json()


def expensive_catalog(factor=20):
    """Same models, prices multiplied so a run costs more than $1."""
    out = []
    for e in DEFAULT_CATALOG:
        p = e["pricing"]
        out.append(catalog_entry(e["id"], prompt=str(float(p["prompt"]) * factor),
                                 completion=str(float(p["completion"]) * factor)))
    return out


def run_of(client, conv_id):
    costs = client.get(f"/api/conversations/{conv_id}").json()["costs"]
    assert len(costs) == 1
    return costs[0]


# ---- Defaults --------------------------------------------------------------

def test_default_limits(client):
    limits = client.get("/api/settings").json()["spending"]
    assert limits["confirm_threshold_usd"] == 1.0
    assert limits["daily_limit_usd"] == 5.0
    assert limits["monthly_limit_usd"] == 25.0


# ---- Estimates -------------------------------------------------------------

def test_estimate_covers_every_stage_model_and_title(client, provider):
    conv_id = new_conversation(client)
    data = estimate(client, conv_id)
    est = data["estimate"]
    stages = {(i["model"], i["stage"]) for i in est["items"]}
    for m in PREFERRED:
        assert (m, "stage1") in stages and (m, "stage2") in stages
    assert ("openai/gpt-6.3-astra", "stage3") in stages
    assert (TITLE_MODEL, "title") in stages
    assert est["title_enabled"] is True
    # Every step can pay its own worst case, and the usual cost is far below the maximum
    for stage in ("stage1", "stage2", "stage3"):
        assert sum(i["max_cost_usd"] for i in est["items"] if i["stage"] == stage) <= est["required_usd"]
    assert 0 < est["typical_usd"] < est["required_usd"] <= est["total_usd"]
    assert sum(m["typical_usd"] for m in est["by_model"]) == pytest.approx(est["typical_usd"], abs=1e-5)
    # Spare money for longer answers is only planned up to the amount that needs no confirmation
    assert est["total_usd"] <= 1.0 and data["requires_confirmation"] is False
    assert data["blocked"] is None
    assert data["balance"]["available"] is True
    assert data["balance"]["credits_remaining_usd"] == 12.5
    assert provider.chat_requests() == []  # estimating never calls a model


def test_reasoning_raises_the_estimate(client):
    conv_id = new_conversation(client)
    base = estimate(client, conv_id)["estimate"]
    config = client.get("/api/settings").json()["configs"][0]
    client.put(f"/api/configs/{config['id']}", json={
        "name": config["name"], "council_models": config["council_models"],
        "chairman_model": config["chairman_model"], "reasoning": {"anthropic/claude-opus-5.6": "medium"},
    })
    with_reasoning = estimate(client, conv_id)["estimate"]
    assert with_reasoning["required_usd"] > base["required_usd"] and with_reasoning["typical_usd"] > base["typical_usd"]
    opus_s1 = next(i for i in with_reasoning["items"]
                   if i["model"] == "anthropic/claude-opus-5.6" and i["stage"] == "stage1")
    assert opus_s1["max_output_tokens"] == 4096 + 8192


def test_estimate_is_an_upper_bound_of_counted_cost(client, provider):
    conv_id = new_conversation(client)
    reserved = estimate(client, conv_id)["estimate"]["total_usd"]
    events_of(submit(client, conv_id))
    run = run_of(client, conv_id)
    assert run["reserved_usd"] == pytest.approx(reserved)
    assert run["totals"]["total"] <= reserved


def test_variable_priced_model_blocks_paid_requests(client, provider):
    set_catalog([e for e in DEFAULT_CATALOG if e["id"] != "google/gemini-4-neon"]
                + [catalog_entry("google/gemini-4-neon", completion="-1")])
    conv_id = new_conversation(client)
    assert estimate(client, conv_id)["blocked"]["code"] == "no_cost_bound"
    r = submit(client, conv_id)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "no_cost_bound"
    assert provider.requests == []


def test_unpriced_title_model_skips_title_but_runs_council(client, provider):
    set_catalog([e for e in DEFAULT_CATALOG if e["id"] != TITLE_MODEL])
    conv_id = new_conversation(client)
    data = estimate(client, conv_id)
    assert data["estimate"]["title_enabled"] is False and data["estimate"]["notes"]
    events = events_of(submit(client, conv_id))
    assert "title_complete" not in [e["type"] for e in events]
    assert provider.chat_requests(TITLE_MODEL) == []


def test_balance_unavailable_does_not_block(client, provider):
    provider.balance_ok = False
    data = estimate(client, new_conversation(client))
    assert data["balance"]["available"] is False and data["balance"]["error"]
    assert data["blocked"] is None


def test_low_balance_warns(client, provider):
    provider.credits = {"total_credits": 10.0, "total_usage": 9.99}
    data = estimate(client, new_conversation(client))
    assert any("balance" in w for w in data["warnings"])


# ---- Confirmation ------------------------------------------------------------

def test_confirmation_required_above_threshold(client, provider):
    set_catalog(expensive_catalog())
    set_limits(client, per_request_limit_usd=100, daily_limit_usd=100, monthly_limit_usd=100)
    conv_id = new_conversation(client)
    data = estimate(client, conv_id)
    total = data["estimate"]["total_usd"]
    assert total > 1 and data["requires_confirmation"] is True

    r = submit(client, conv_id)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirmation_required"
    r = submit(client, conv_id, approve=total / 2)  # approved less than the estimate
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirmation_required"
    assert provider.requests == []
    assert client.get(f"/api/conversations/{conv_id}").json()["messages"] == []

    events_of(submit(client, conv_id, approve=total))
    assert provider.chat_requests() != []


def test_always_confirm(client, provider):
    set_limits(client, always_confirm=True)
    conv_id = new_conversation(client)
    data = estimate(client, conv_id)
    assert data["requires_confirmation"] is True
    assert submit(client, conv_id).status_code == 409
    events_of(submit(client, conv_id, approve=data["estimate"]["total_usd"]))


# ---- Limits ------------------------------------------------------------------

def test_per_request_limit(client, provider):
    conv_id = new_conversation(client)
    needed = estimate(client, conv_id)["estimate"]["required_usd"]
    # Between what is needed and what could be used, the run simply gets the limit
    set_limits(client, per_request_limit_usd=round(needed + 0.05, 2))
    data = estimate(client, conv_id)
    assert data["blocked"] is None and data["estimate"]["total_usd"] == pytest.approx(round(needed + 0.05, 2))
    assert data["resources"]["limited_by"] == "The limit for one assignment"
    set_limits(client, per_request_limit_usd=round(needed / 2, 4))
    assert estimate(client, conv_id)["blocked"]["code"] == "per_request_limit"
    r = submit(client, conv_id, approve=100)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "per_request_limit"
    assert provider.requests == []


def test_daily_limit_counts_recorded_spending(client, provider):
    first = new_conversation(client)
    events_of(submit(client, first))
    spent = run_of(client, first)["totals"]["total"]
    assert spent > 0

    second = new_conversation(client)
    data = estimate(client, second)
    total = data["estimate"]["required_usd"]
    assert data["limits"]["day_spent_usd"] == pytest.approx(spent)

    # Just too little room: blocked, nothing sent
    set_limits(client, daily_limit_usd=round(spent + total - 0.001, 6))
    assert estimate(client, second)["blocked"]["code"] == "daily_limit"
    calls_before = len(provider.requests)
    r = submit(client, second)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "daily_limit"
    assert len(provider.requests) == calls_before

    # Just enough room: allowed
    set_limits(client, daily_limit_usd=round(spent + total + 0.001, 6))
    events_of(submit(client, second))


def test_monthly_limit(client, provider):
    conv_id = new_conversation(client)
    set_limits(client, monthly_limit_usd=round(estimate(client, conv_id)["estimate"]["required_usd"] / 2, 4))
    r = submit(client, conv_id)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "monthly_limit"


def test_limits_validation_and_persistence(client):
    assert client.put("/api/spending/limits", json={"daily_limit_usd": -1}).status_code == 422
    assert client.put("/api/spending/limits", json={"timezone": "Mars/Base"}).status_code == 422
    assert client.put("/api/spending/limits", json={"stage1_max_tokens": 10}).status_code == 422
    assert client.put("/api/spending/limits", json={"per_request_usd": 1}).status_code == 422  # not a limit: refused, not ignored
    assert client.put("/api/spending/limits", json={"resource_economy_usd": 9}).status_code == 422  # more than the profile above it
    set_limits(client, daily_limit_usd=3, timezone="America/Chicago", stage1_max_tokens=2000)
    limits = settings_store.get_spending_limits()
    assert limits["daily_limit_usd"] == 3 and limits["timezone"] == "America/Chicago"
    assert limits["monthly_limit_usd"] == 25.0  # untouched


def test_output_limits_are_sent_and_may_flex_only_within_the_approved_money(client, provider):
    caps = {"stage1_max_tokens": 1000, "stage2_max_tokens": 500, "stage3_max_tokens": 700, "title_max_tokens": 20}
    set_limits(client, **caps, flexible_output=False)
    events_of(submit(client, new_conversation(client)))
    assert sorted({r["max_tokens"] for r in provider.requests}) == [20, 500, 700, 1000]

    # Otherwise spare money makes room for longer answers, so none is cut off at the planned length
    provider.requests.clear()
    set_limits(client, flexible_output=True)
    conv_id = new_conversation(client)
    events_of(submit(client, conv_id))
    assert all(r["max_tokens"] > 1000 for r in provider.requests if r["model"] != TITLE_MODEL)
    run = run_of(client, conv_id)
    for stage in ("stage1", "stage2", "stage3"):
        assert sum(c["bound_usd"] for c in run["calls"] if c["stage"] == stage) <= run["reserved_usd"] + 1e-9


# ---- Recording actual costs ------------------------------------------------------

def test_provider_reported_costs_recorded_by_model_stage_and_conversation(client, provider):
    provider.costs = {"openai/gpt-6.3-astra": 0.01, "anthropic/claude-opus-5.6": 0.02,
                      "google/gemini-4-neon": 0.005, TITLE_MODEL: 0.0001}
    conv_id = new_conversation(client)
    events = events_of(submit(client, conv_id))
    cost_event = next(e for e in events if e["type"] == "cost")
    run = run_of(client, conv_id)
    assert cost_event["data"]["totals"] == run["totals"]
    # stage1 + stage2 for 3 members, stage3 for chairman, title
    expected = 0.01 * 3 + 0.02 * 2 + 0.005 * 2 + 0.0001
    assert run["totals"]["confirmed"] == pytest.approx(expected)
    assert run["totals"]["estimated"] == 0 and run["totals"]["unconfirmed"] == 0
    by_model = {m["model"]: m["total"] for m in run["by_model"]}
    assert by_model["openai/gpt-6.3-astra"] == pytest.approx(0.03)
    by_stage = {s["stage"]: s["total"] for s in run["by_stage"]}
    assert by_stage["stage3"] == pytest.approx(0.01)
    assert by_stage["title"] == pytest.approx(0.0001)

    dash = client.get("/api/spending?period=day").json()
    for period in ("day", "week", "month", "lifetime"):
        assert dash["periods"][period]["confirmed"] == pytest.approx(expected)
    conv = next(c for c in dash["by_conversation"] if c["conversation_id"] == conv_id)
    assert conv["title"] == "Short Title" and conv["total"] == pytest.approx(expected)
    assert {m["model"] for m in dash["by_model"]} >= set(PREFERRED)
    assert dash["remaining"]["day"] == pytest.approx(5 - expected)


def test_cost_computed_from_tokens_is_marked_estimated(client, provider):
    for m in PREFERRED:
        provider.behaviour[m] = "no_cost"
    conv_id = new_conversation(client)
    events_of(submit(client, conv_id))
    run = run_of(client, conv_id)
    assert run["totals"]["estimated"] > 0
    computed = [c for c in run["calls"] if c["cost_source"] == "computed"]
    # 120 prompt tokens at $3/M + 60 completion tokens at $15/M
    assert computed[0]["cost_usd"] == pytest.approx((120 * 3 + 60 * 15) / 1e6)


def test_missing_usage_is_counted_at_upper_bound(client, provider):
    provider.behaviour["google/gemini-4-neon"] = "no_usage"
    conv_id = new_conversation(client)
    events_of(submit(client, conv_id))
    run = run_of(client, conv_id)
    gem = [c for c in run["calls"] if c["model"] == "google/gemini-4-neon"]
    assert all(c["category"] == "unconfirmed" and c["amount_usd"] == c["bound_usd"] for c in gem)


# ---- Failures -----------------------------------------------------------------

def test_failures_are_not_retried_and_are_counted_conservatively(client, provider):
    provider.behaviour = {"anthropic/claude-opus-5.6": "http500", "google/gemini-4-neon": "timeout"}
    conv_id = new_conversation(client)
    events = events_of(submit(client, conv_id))
    # Exactly one attempt per stage (original methodology asks every member
    # to rank in stage 2); nothing is retried
    for model in ("anthropic/claude-opus-5.6", "google/gemini-4-neon"):
        reqs = provider.chat_requests(model)
        stage2 = [r for r in reqs if r["messages"][-1]["content"].startswith("You are an independent reviewer")]
        assert len(reqs) == 2 and len(stage2) == 1
    stage1 = next(e for e in events if e["type"] == "stage1_complete")
    assert set(stage1["failed_models"]) == {"anthropic/claude-opus-5.6", "google/gemini-4-neon"}
    run = run_of(client, conv_id)
    unknown = [c for c in run["calls"] if c["status"] == "unknown"]
    assert {c["model"] for c in unknown} == {"anthropic/claude-opus-5.6", "google/gemini-4-neon"}
    assert all(c["amount_usd"] == c["bound_usd"] > 0 for c in unknown)
    assert run["totals"]["unconfirmed"] == pytest.approx(sum(c["bound_usd"] for c in unknown))


def test_rejected_request_counts_zero(client, provider):
    provider.behaviour = {"anthropic/claude-opus-5.6": "http400"}
    conv_id = new_conversation(client)
    events_of(submit(client, conv_id))
    run = run_of(client, conv_id)
    rejected = [c for c in run["calls"] if c["status"] == "rejected"]
    assert rejected and all(c["amount_usd"] == 0 for c in rejected)


def test_all_members_fail_skips_paid_stages_2_and_3(client, provider):
    provider.behaviour = {m: "http500" for m in PREFERRED}
    conv_id = new_conversation(client)
    events = events_of(submit(client, conv_id))
    stages = {r["model"] for r in provider.requests if "Title:" not in r["messages"][-1]["content"]}
    assert len([r for r in provider.requests if r["messages"][-1]["content"].startswith("You are an independent reviewer")]) == 0
    assert stages == set(PREFERRED)
    assert next(e for e in events if e["type"] == "stage3_complete")["data"]["model"] == "error"


def test_error_body_with_http_200_is_handled(client, provider):
    provider.behaviour = {"google/gemini-4-neon": "error200"}
    conv_id = new_conversation(client)
    events = events_of(submit(client, conv_id))
    stage1 = next(e for e in events if e["type"] == "stage1_complete")
    assert "google/gemini-4-neon" in stage1["failed_models"]


def test_untracked_paid_call_is_refused(provider):
    assert current_run.get() is None
    result = asyncio.run(openrouter.query_model("openai/gpt-6.3-astra", [{"role": "user", "content": "hi"}]))
    assert result is None
    assert provider.requests == []


def test_call_exceeding_reservation_is_skipped(client, provider):
    run_id = spending.reserve(new_conversation(client), new_key(), {"total_usd": 0.0001}, None, "t")
    tracker = spending.RunTracker(run_id, 0.0001, {})
    token = current_run.set(tracker)
    try:
        result = asyncio.run(openrouter.query_model("openai/gpt-6.3-astra", [{"role": "user", "content": "hi"}]))
    finally:
        current_run.reset(token)
    assert result is None and provider.requests == []
    assert tracker.refused and "more than the $0.0001 left" in tracker.refused[0]["reason"]


# ---- Interruption --------------------------------------------------------------

def test_restart_marks_interrupted_runs_and_keeps_charges(client, provider):
    conv_id = new_conversation(client)
    est = estimate(client, conv_id)["estimate"]
    run_id = spending.reserve(conv_id, new_key(), est, None, "Preferred council")
    tracker = spending.RunTracker(run_id, est["total_usd"], {})
    call = tracker.begin_call("openai/gpt-6.3-astra", "stage1", [{"role": "user", "content": "hi"}])
    assert call is not None

    # While active, the whole reservation counts against the limits
    assert spending.limit_status()["day_spent_usd"] == pytest.approx(est["total_usd"])

    assert spending.recover_interrupted() == 1  # what happens on startup
    run = spending.get_run(run_id)
    assert run["status"] == "interrupted"
    assert run["calls"][0]["status"] == "unknown"
    # Only the in-flight call stays charged, at its upper bound
    assert run["totals"]["total"] == pytest.approx(call.bound)
    assert spending.limit_status()["day_spent_usd"] == pytest.approx(call.bound)


def test_cancelled_run_records_in_flight_calls(client, provider):
    provider.behaviour = {m: "hang" for m in PREFERRED}
    conv_id = new_conversation(client)
    request = planning.SendMessageRequest(content="hi", idempotency_key=new_key())

    async def scenario():
        started = await runs.start_run(conv_id, request)
        while len(provider.chat_requests()) < 3:
            await asyncio.sleep(0.01)
        started["task"].cancel()
        with pytest.raises(asyncio.CancelledError):
            await started["task"]
        return started["run_id"]

    run_id = asyncio.run(scenario())
    run = spending.get_run(run_id)
    assert run["status"] == "interrupted"
    stage1 = [c for c in run["calls"] if c["stage"] == "stage1"]
    assert len(stage1) == 3 and all(c["status"] == "unknown" for c in stage1)
    assert run["totals"]["unconfirmed"] > 0


# ---- Duplicates and concurrency -------------------------------------------------

def test_duplicate_submission_is_rejected(client, provider):
    conv_id = new_conversation(client)
    key = new_key()
    events_of(submit(client, conv_id, key=key))
    calls_after_first = len(provider.requests)
    r = submit(client, conv_id, key=key)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    r = submit(client, new_conversation(client), key=key)  # same key, other conversation
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    assert len(provider.requests) == calls_after_first


async def _login(ac):
    r = await ac.post("/login", data={"password": "test-password"})
    assert r.status_code == 303


def test_concurrent_submissions_cannot_exceed_daily_limit(client, provider):
    provider.delay = 0.05
    probe = new_conversation(client)
    needed = estimate(client, probe)["estimate"]["required_usd"]
    limit = round(needed * 1.5, 4)  # room for exactly one
    set_limits(client, daily_limit_usd=limit)
    convs = [new_conversation(client) for _ in range(4)]

    async def scenario():
        transport = httpx.ASGITransport(app=main.app)
        async with RealAsyncClient(transport=transport, base_url="http://testserver") as ac:
            await _login(ac)
            return await asyncio.gather(*[
                ac.post(f"/api/conversations/{c}/message/stream",
                        json={"content": "What should I do?", "idempotency_key": new_key()})
                for c in convs
            ])

    responses = asyncio.run(scenario())
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 402, 402, 402]
    assert all(r.json()["detail"]["code"] == "daily_limit" for r in responses if r.status_code == 402)
    assert spending.limit_status()["day_spent_usd"] <= limit


def test_concurrent_submissions_to_same_conversation(client, provider):
    provider.delay = 0.05
    conv_id = new_conversation(client)

    async def scenario():
        transport = httpx.ASGITransport(app=main.app)
        async with RealAsyncClient(transport=transport, base_url="http://testserver") as ac:
            await _login(ac)
            return await asyncio.gather(*[
                ac.post(f"/api/conversations/{conv_id}/message/stream",
                        json={"content": "Q", "idempotency_key": new_key()})
                for _ in range(3)
            ])

    responses = asyncio.run(scenario())
    assert sorted(r.status_code for r in responses) == [200, 409, 409]
    codes = {r.json()["detail"]["code"] for r in responses if r.status_code == 409}
    assert codes == {"conversation_busy"}


def test_reservations_are_atomic_across_threads(client):
    set_limits(client, daily_limit_usd=5, monthly_limit_usd=100, per_request_limit_usd=5)
    results = []
    barrier = threading.Barrier(20)

    def worker(i):
        barrier.wait()
        try:
            spending.reserve(f"00000000-0000-0000-0000-{i:012d}", new_key(), {"total_usd": 1.0}, 1.0, "t")
            results.append("ok")
        except spending.SpendingBlocked as e:
            results.append(e.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 5
    assert results.count("daily_limit") == 15


def test_spending_records_survive_restart(client, provider):
    conv_id = new_conversation(client)
    events_of(submit(client, conv_id))
    before = client.get("/api/spending").json()["periods"]["lifetime"]
    spending._schema_ready = False  # simulate a fresh process opening the same database
    assert client.get("/api/spending").json()["periods"]["lifetime"] == before
    assert before["total"] > 0
