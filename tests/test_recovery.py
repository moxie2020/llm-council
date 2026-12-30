"""When something goes wrong on the way: what is kept, what is paid twice (nothing), and what lost calls count."""

import asyncio
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from backend import checkpoints, council, estimates, investigate, mcp_server, runs, settings_store, spending, storage
from backend.run_context import current_pot
from conftest import PREFERRED, FakeOpenRouter, events_of, new_conversation, new_key, set_limits, submit, tool_call

ASTRA, OPUS, NEON = PREFERRED
CHAIR = "x-ai/grok-9"  # not a member, so that it can fail alone
ROOMY = {"per_request_limit_usd": 25, "daily_limit_usd": 25, "monthly_limit_usd": 50, "confirm_threshold_usd": 5, "research_daily_limit_usd": 25}


@pytest.fixture
def separate_chair(client):
    config = settings_store.get_active_config()
    settings_store.update_config(config["id"], {**config, "chairman_model": CHAIR})
    return client


def ask(client, conv, **body):
    return events_of(client.post(f"/api/conversations/{conv}/message/stream", json={
        "content": "Should we lease or buy the vans?", "mode": "council", "idempotency_key": new_key(), "approved_max_usd": 100, **body}))


def finish(client, conv):
    preview = client.post(f"/api/conversations/{conv}/resume/estimate").json()
    with client as live:  # keeps the server's event loop running for the background job
        r = live.post(f"/api/conversations/{conv}/resume", json={"idempotency_key": new_key(), "approved_max_usd": preview["estimate"]["total_usd"]})
        assert r.status_code == 200, r.text
        for _ in range(200):
            shown = live.get(f"/api/conversations/{conv}").json()
            if not shown["active_run"]:
                return preview, shown
            threading.Event().wait(0.02)
    raise AssertionError("the run did not finish")


# --- An answer without what was asked for ----------------------------------------------------------------

def test_a_failed_synthesis_costs_only_the_synthesis_to_finish(separate_chair, provider):
    client, conv = separate_chair, new_conversation(separate_chair)
    provider.behaviour[CHAIR] = "http500"
    events = ask(client, conv)
    assert events[-1] == {"type": "complete", "unfinished": True}
    shown = client.get(f"/api/conversations/{conv}").json()
    first = shown["messages"][-1]
    assert first["stage3"]["error"] and "502" in first["stage3"]["response"] and len(first["stage1"]) == 3  # the answers can be read meanwhile
    assert shown["interrupted"]["saved"] == ["3 of 3 answers", "evaluation"] and shown["interrupted"]["shown"] is True
    assert shown["costs"][0]["status"] == "failed"
    assert client.put(f"/api/conversations/{conv}/messages/1/rating", json={"best": OPUS}).status_code == 200

    provider.behaviour.clear()
    sent = len(provider.requests)
    preview, done = finish(client, conv)
    assert [i["stage"] for i in preview["estimate"]["items"]] == ["stage3"]
    assert [r["model"] for r in provider.requests[sent:]] == [CHAIR]
    answer = done["messages"][-1]
    assert len(done["messages"]) == 2 and done["interrupted"] is None and "unfinished" not in answer
    assert answer["stage1"] == first["stage1"] and answer["stage2"] == first["stage2"] and answer["stage3"]["response"] == f"answer from {CHAIR}"
    assert answer["owner_rating"] == {"best": OPUS} and answer["council"]["earlier_runs"] == [shown["costs"][0]["run_id"]]
    assert list(Path(checkpoints.CHECKPOINTS_DIR).glob("*.json")) == [] or checkpoints.load(shown["costs"][0]["run_id"]) is None


def test_a_synthesis_can_fail_more_than_once(separate_chair, provider):
    client, conv = separate_chair, new_conversation(separate_chair)
    provider.behaviour[CHAIR] = "http500"
    ask(client, conv)
    _, again = finish(client, conv)
    assert len(again["messages"]) == 2 and again["interrupted"]["saved"] == ["3 of 3 answers", "evaluation"]
    provider.behaviour.clear()
    _, done = finish(client, conv)
    assert done["interrupted"] is None and len(done["messages"][-1]["council"]["earlier_runs"]) == 2 and len(done["costs"]) == 3
    assert len(provider.chat_requests(OPUS)) == 2  # one answer and one evaluation, however often the end was tried


def test_when_nobody_answers_the_question_can_be_asked_again_without_typing_it(client, provider):
    conv = new_conversation(client)
    provider.behaviour.update({m: "http500" for m in PREFERRED})
    ask(client, conv, mode="comparison")
    shown = client.get(f"/api/conversations/{conv}").json()
    assert shown["interrupted"]["saved"] == [] and sorted(shown["messages"][-1]["failed_models"]) == sorted(PREFERRED)
    provider.behaviour.clear()
    _, done = finish(client, conv)
    assert len(done["messages"][-1]["stage1"]) == 3 and done["messages"][-1]["failed_models"] == [] and done["interrupted"] is None


def test_research_that_failed_is_done_again_only_if_nobody_has_answered_without_it(client, provider):
    set_limits(client, **ROOMY)
    conv = new_conversation(client)
    provider.behaviour.update({m: "http500" for m in PREFERRED})
    ask(client, conv, web=True, approach="economical", investigation="quick")
    assert client.get(f"/api/conversations/{conv}").json()["interrupted"]["saved"] == []
    provider.behaviour.clear()
    sent = len(provider.requests)
    _, done = finish(client, conv)
    answer = done["messages"][-1]
    assert answer["research"]["report"] and answer["failed_models"] == []
    prompts = json.dumps([r["messages"] for r in provider.requests[sent:]])
    assert "RESEARCH FOR THIS QUESTION FAILED" not in prompts  # the note of the first attempt is gone

    # Members already answered without it: going back would mean asking them again
    plan = {"researcher": NEON, "checker": None, "tier": "quick", "web": True, "findings": True}
    e = asyncio.run(spending.estimate_run("Q", PREFERRED, ASTRA, {}, include_title=False, research=plan,
                                          progress={"stage1": [{"model": OPUS, "response": "x"}], "report": None}))
    assert "research" not in {i["stage"] for i in e["items"]}


def test_a_discarded_answer_stays_as_it_is(separate_chair, provider):
    client, conv = separate_chair, new_conversation(separate_chair)
    provider.behaviour[CHAIR] = "http500"
    ask(client, conv)
    assert client.delete(f"/api/conversations/{conv}/resume").json() == {"discarded": True}
    shown = client.get(f"/api/conversations/{conv}").json()
    assert shown["interrupted"] is None and len(shown["messages"][-1]["stage1"]) == 3


def test_an_assistant_learns_that_the_synthesis_is_missing(separate_chair, provider):
    client, conv = separate_chair, new_conversation(separate_chair)
    provider.behaviour[CHAIR] = "http500"
    ask(client, conv)
    c = storage.get_conversation(conv)
    c["consultation"] = {"agent_id": "a", "agent_name": "A", "tool": "ask_council", "assignment": None}
    storage.save_conversation(c)
    out = mcp_server._consultation({"id": "a", "project_ids": []}, conv)
    assert out["status"] == "failed" and "without its synthesis" in out["incomplete"] and "Answer A" in out["answer"]


def test_an_unfinished_answer_is_replaced_only_by_one_that_keeps_every_word(client):
    conv = new_conversation(client)
    storage.add_user_message(conv, "Q")
    first = [{"model": OPUS, "response": "first"}]
    storage.add_assistant_message(conv, first, [], None, unfinished="r1")
    storage.add_assistant_message(conv, [{"model": OPUS, "response": "another"}], [], None)
    assert [m.get("stage1") for m in storage.get_conversation(conv)["messages"]][1:] == [first, [{"model": OPUS, "response": "another"}]]


# --- Errors of our own -----------------------------------------------------------------------------------

def test_a_lookup_that_breaks_costs_a_lookup_and_not_the_council(client, provider, monkeypatch):
    set_limits(client, **ROOMY)
    pid = client.post("/api/projects", json={"name": "Vans"}).json()["id"]
    client.post(f"/api/projects/{pid}/documents", files={"file": ("notes.md", b"Leasing costs 300 a month.\n", "text/markdown")})
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]

    def broken(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(investigate.Kit, "_project", broken)
    provider.responder = lambda body: {"content": "", "tool_calls": [tool_call("list_documents")]} if (
        body.get("tools") and body.get("tool_choice") != "none" and not any(m["role"] == "tool" for m in body["messages"])) else None
    events = ask(client, conv, approach="independent", investigation="quick")
    done = next(e for e in events if e["type"] == "stage1_complete")
    assert len(done["data"]) == 3 and done["failed_models"] == []
    told = [m["content"] for r in provider.requests for m in r["messages"] if m["role"] == "tool"]
    assert told and all("isn't working right now" in t for t in told)


def test_one_members_error_is_not_the_end_of_the_others(client, provider, monkeypatch):
    real = council.query_model

    async def query(model, *args, **kwargs):
        if model == OPUS and kwargs.get("stage") in ("stage1", "stage2"):
            raise RuntimeError("something unforeseen")
        return await real(model, *args, **kwargs)
    monkeypatch.setattr(council, "query_model", query)
    conv = new_conversation(client)
    events = ask(client, conv)
    done = next(e for e in events if e["type"] == "stage1_complete")
    assert done["failed_models"] == [OPUS] and "an error on the server" in done["failure_reasons"][OPUS]
    assert next(e for e in events if e["type"] == "stage3_complete")["data"]["response"] == f"answer from {ASTRA}"
    assert events[-1] == {"type": "complete", "unfinished": False}


def tracker(run_id="r1", usd=5.0, **kw):
    return spending.RunTracker(run_id, usd, {}, **kw)


def test_nothing_can_be_spent_once_a_run_is_over(client):
    t = tracker()
    assert t.begin_call(OPUS, "stage1", [{"role": "user", "content": "hi"}]) is not None
    t.close()
    assert t.begin_call(OPUS, "stage1", [{"role": "user", "content": "hi"}]) is None


def test_a_question_that_cannot_be_stored_gives_its_money_and_key_back(client, provider, monkeypatch):
    conv, key = new_conversation(client), new_key()

    def full(*_a):
        raise OSError("No space left on device")
    with monkeypatch.context() as m:
        m.setattr(runs.storage, "add_user_message", full)
        with pytest.raises(OSError):
            submit(client, conv, approve=5, key=key)
    assert spending.limit_status()["day_spent_usd"] == 0 and provider.requests == []
    assert events_of(submit(client, conv, approve=5, key=key))[-1]["type"] == "complete"


# --- Rounds -------------------------------------------------------------------------------------------------

def test_an_error_before_the_first_call_does_not_leave_the_conversation_busy(client, provider, monkeypatch):
    conv, real = new_conversation(client), spending.RunTracker
    monkeypatch.setattr(spending, "RunTracker", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert ask(client, conv, mode="single")[-1]["type"] == "error" and provider.requests == []
    monkeypatch.setattr(spending, "RunTracker", real)
    assert ask(client, conv, mode="single")[-1]["type"] == "complete"


def test_a_round_after_a_failed_one_builds_on_the_last_synthesis_there_is(separate_chair, provider):
    client, conv = separate_chair, new_conversation(separate_chair)
    ask(client, conv, mode="extended")

    def go(kind):
        r = client.post(f"/api/conversations/{conv}/rounds/stream", json={"kind": kind, "idempotency_key": new_key(), "approved_max_usd": 100})
        return next(e["data"] for e in events_of(r) if e["type"] == "round_complete")
    provider.behaviour[CHAIR] = "http500"
    assert go("rebuttal")["synthesis"]["error"]
    provider.behaviour.clear()
    sent = len(provider.requests)
    assert not go("reconsideration")["synthesis"].get("error")
    prompts = json.dumps([r["messages"] for r in provider.requests[sent:]])
    assert "Unable to generate" not in prompts and CHAIR not in prompts.replace(f"answer from {CHAIR}", "")


# --- What a lost call counts ----------------------------------------------------------------------------------

def one_answer(client, **body):
    conv = new_conversation(client)
    ask(client, conv, mode="single", single_model=OPUS, **body)
    return [c for r in client.get(f"/api/conversations/{conv}").json()["costs"] for c in r["calls"] if c["stage"] == "stage1"]


def test_without_a_connection_nothing_was_sent_and_nothing_counts(client, provider, monkeypatch):
    async def no_route(self, request):
        if request.url.path.endswith("/chat/completions"):
            raise httpx.ConnectError("no route to host", request=request)
        return await FakeOpenRouter.handle(self, request)
    provider.handle = no_route.__get__(provider)
    [call] = one_answer(client)
    assert call["category"] == "none" and call["amount_usd"] == 0 and "nothing was sent" in call["error"]
    assert spending.limit_status()["day_spent_usd"] == 0


def test_the_id_of_a_refusal_never_stands_for_the_request_that_followed(client, provider):
    real, tries = provider.handle, []

    async def handle(request):
        if not request.url.path.endswith("/chat/completions") or json.loads(request.content)["model"] != OPUS:
            return await real(request)
        tries.append(1)
        if len(tries) == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}}, headers={"retry-after": "0", "x-generation-id": "gen-refused"})
        raise httpx.ReadTimeout("lost", request=request)
    provider.handle = handle
    provider.generations["gen-refused"] = {"total_cost": 0.0}
    [call] = one_answer(client)
    assert len(tries) == 2 and call["category"] == "unconfirmed"
    assert client.post("/api/spending/reconcile").json()["settled"] == 0  # the refusal's zero says nothing about it


def age(minutes):
    then = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    with spending.connection() as conn:
        conn.execute("UPDATE calls SET finished_at = ?", (then,))


@pytest.fixture
def totals(provider):
    """OpenRouter's own totals for the key, which a test can set."""
    real, value = provider.handle, {"day": 0.5, "month": 3.0}

    async def handle(request):
        if request.url.path.endswith("/key"):
            return httpx.Response(200, json={"data": {"usage_daily": value["day"], "usage_monthly": value["month"], "limit": None}})
        return await real(request)
    provider.handle = handle
    return value


def spent():
    return spending.limit_status()["day_spent_usd"]


def reconcile(client):
    r = client.post("/api/spending/reconcile").json()
    assert r["error"] is None
    return r


def test_calls_that_openrouter_never_billed_stop_counting(client, provider, totals):
    """After an outage: errors without an ID, whose cost OpenRouter's total for the key shows to be nothing."""
    provider.behaviour[OPUS] = "http500"
    [call] = one_answer(client)
    held = call["bound_usd"]
    assert spent() == pytest.approx(held, abs=1e-3) and client.get("/api/spending").json()["unsettled"] == 1

    totals.update(day=0.0, month=0.0)  # less than what is known to have been spent: the total is behind
    with spending.connection() as conn:
        conn.execute("UPDATE calls SET cost_usd = 0.01 WHERE status = 'ok'")
    age(30)
    assert reconcile(client)["settled"] == 0 and spent() > held

    totals.update(day=0.01, month=0.01)
    age(2)  # too fresh: the provider may still be counting
    assert reconcile(client)["open"] == 1
    age(30)
    done = reconcile(client)
    assert done["settled"] == 1 and done["released_usd"] == pytest.approx(held) and done["open"] == 0
    assert spent() == pytest.approx(0.01) and client.get("/api/spending").json()["unsettled"] == 0
    conv = client.get("/api/conversations").json()[0]["id"]
    [call] = [c for r in client.get(f"/api/conversations/{conv}").json()["costs"] for c in r["calls"] if c["stage"] == "stage1"]
    assert call["category"] == "none" and "not billed" in call["error"]


def test_a_lost_call_counts_at_most_what_the_total_leaves(client, provider, totals):
    provider.behaviour[OPUS] = "timeout"
    [call] = one_answer(client)
    totals.update(day=0.02, month=9.0)
    age(30)  # its connection was lost: it may still be running over there
    assert reconcile(client)["released_usd"] == 0
    age(90)
    done = reconcile(client)
    assert done["settled"] == 0 and done["open"] == 1 and spent() == pytest.approx(0.02, abs=1e-4) and call["bound_usd"] > 0.02


def test_the_totals_of_another_key_prove_nothing(client, provider, totals, monkeypatch):
    provider.behaviour[OPUS] = "http500"
    one_answer(client)
    held = spent()
    age(90)
    totals.update(day=0.0, month=0.0)
    monkeypatch.setattr(spending, "OPENROUTER_API_KEY", "a-new-key")
    assert reconcile(client)["settled"] == 0 and spent() == held


def test_a_limit_says_how_much_of_it_is_uncertain(client, provider):
    provider.behaviour[OPUS] = "http500"
    one_answer(client)
    set_limits(client, daily_limit_usd=round(spent() + 0.01, 2))
    r = client.post(f"/api/conversations/{new_conversation(client)}/message", json={
        "content": "Q", "mode": "single", "single_model": OPUS, "idempotency_key": new_key(), "approved_max_usd": 5})
    assert r.status_code == 402 and "whose real cost isn't known" in r.json()["detail"]["message"]


# --- An approval is for one plan ---------------------------------------------------------------------------------

def test_an_approval_is_not_used_for_something_less_than_was_approved(client, provider):
    set_limits(client, **ROOMY)
    conv = new_conversation(client)
    body = {"content": "Should we acquire our largest competitor? Investigate the market and the legal exposure.", "mode": "council", "web": True}
    seen = client.post(f"/api/conversations/{conv}/estimate", json=body).json()
    assert seen["plan"] == client.post(f"/api/conversations/{conv}/estimate", json=body).json()["plan"]
    approve = {**body, "idempotency_key": new_key(), "approved_max_usd": seen["estimate"]["total_usd"], "approved_plan": seen["plan"]}

    # Meanwhile another question took most of today's money, so that this one could only run with less research
    set_limits(client, daily_limit_usd=round(seen["estimate"]["required_usd"] * 0.9, 2))
    now = client.post(f"/api/conversations/{conv}/estimate", json=body).json()
    assert now["blocked"] is None and now["plan"] != seen["plan"]
    r = client.post(f"/api/conversations/{conv}/message/stream", json=approve)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirmation_required" and "has changed" in r.json()["detail"]["message"]
    assert provider.requests == [] and client.get(f"/api/conversations/{conv}").json()["messages"] == []

    set_limits(client, **ROOMY)
    assert events_of(client.post(f"/api/conversations/{conv}/message/stream", json=approve))[-1]["type"] == "complete"


# --- How a run's money is shared out ---------------------------------------------------------------------------------

def item(member, stage, worst, room, **extra):
    return {"member": member, "stage": stage, "max_cost_usd": worst, "likely_usd": 0.6 * worst, "room_usd": room, **extra}


LATER = 3 * 0.2 + 0.5  # worst case of evaluation and synthesis in the plan below


def shared(usd, web=False, before=(), **kw):
    """Three members that look things up, then their evaluations and a synthesis."""
    return tracker(usd=usd, planned=[*before, *(item(m, "stage1", 0.5, 4.5, lookups="deep", web=web) for m in PREFERRED),
                                     *(item(m, "stage2", 0.2, 2.2) for m in PREFERRED), item(CHAIR, "stage3", 0.5, 3.5)], **kw)


def test_spare_money_goes_to_lookups_before_length(client):
    t = shared(9.0)
    with t.pot(ASTRA, "stage1") as a, t.pot(OPUS, "stage1") as b, t.pot(NEON, "stage1") as c:
        assert a.remaining == pytest.approx(b.remaining) and b.remaining == pytest.approx(c.remaining)  # not less for whoever begins last
        assert a.remaining + b.remaining + c.remaining > 0.75 * 9
        assert t.remaining + 3 * 0.2 >= LATER  # a member is likely to give back 0.2


def test_length_is_paid_for_only_by_what_is_spare_in_any_case(client):
    """When models write more than planned, nothing of what they were expected to give back comes back."""
    t = tracker(usd=1.2, planned=[*(item(m, "stage2", 0.2, 2.2) for m in PREFERRED), item(CHAIR, "stage3", 0.5, 3.5)])
    calls = [t.begin_call(m, "stage2", [{"role": "user", "content": "x"}]) for m in PREFERRED]
    assert t.remaining >= 0.5 and sum(c.bound for c in calls) <= 0.7


def test_what_one_member_leaves_over_lets_another_go_on(client):
    t = shared(9.0)
    with t.pot(ASTRA, "stage1") as a, t.pot(NEON, "stage1"):
        with t.pot(OPUS, "stage1") as b:
            share = a.remaining
            assert not t.top_up(a, 0.01)  # nobody has answered yet, and the rest is for later steps
            current_pot.set(b)
            t.finish_call(t.begin_call(OPUS, "stage1", [{"role": "user", "content": "x"}]), "ok", {"cost": 0.1, "prompt_tokens": 1, "completion_tokens": 1})
        # Opus used 0.1, and later steps count on 0.2 from it
        assert not t.top_up(a, share - 0.25) and a.remaining == share
        assert t.top_up(a, share - 0.35) and a.remaining == pytest.approx(2 * share - 0.35)
        assert not t.top_up(a, 0.1)
    assert not t.top_up(a, 0.01)  # it has answered itself
    assert t.remaining == pytest.approx(9.0 - 0.1)


def test_more_lookups_never_cost_the_later_steps_what_they_need(client):
    t = shared(2.0)
    with t.pot(ASTRA, "stage1") as a:
        with t.pot(NEON, "stage1"):
            with t.pot(OPUS, "stage1") as b:
                left_over = b.remaining
            while t.top_up(a, 0.01):
                pass
            assert 0.1 < a.remaining - left_over < left_over
            assert t.remaining + 2 * 0.2 == pytest.approx(LATER, abs=0.011)  # what both that still work are likely to give back
        while t.top_up(a, 0.01):
            pass
        assert t.remaining + 0.2 == pytest.approx(LATER, abs=0.011)


def test_what_a_member_without_lookups_used_is_not_there_for_others(client):
    t = shared(2.0)
    with t.pot(ASTRA, "stage1") as a:
        current_pot.set(None)  # Opus can't look anything up: one ordinary call, which costs more than was likely
        call = t.begin_call(OPUS, "stage1", [{"role": "user", "content": "x"}])
        t.finish_call(call, "ok", {"cost": 0.45, "prompt_tokens": 1, "completion_tokens": 1})
        with t.pot(NEON, "stage1"):
            pass
        while t.top_up(a, 0.01):
            pass
        assert t.remaining + 0.2 >= LATER - 0.011


def test_members_lookups_are_not_paid_for_by_what_the_researcher_still_wants(client):
    t = shared(9.0, before=[item(NEON, "research", 0.5, 4.5, lookups="deep", web=False)])
    with t.pot(NEON, "gather") as researcher:
        assert t.remaining > 4 and not t.top_up(researcher, 0.01)


def test_members_share_what_is_left_for_web_research(client):
    plan = [item(m, "stage1", 0.5, 4.5, lookups="deep", web=True) for m in PREFERRED] + [item(CHAIR, "stage3", 0.5, 3.5)]
    t = tracker(usd=20.0, planned=plan, research_usd=3.0)
    with t.pot(ASTRA, "stage1", web=True) as a, t.pot(OPUS, "stage1", web=True) as b, t.pot(NEON, "stage1", web=True) as c:
        assert [p.remaining for p in (a, b, c)] == pytest.approx([1.0] * 3)  # nobody arrives too late
        current_pot.set(a)
        call = t.begin_call(ASTRA, "investigate", [{"role": "user", "content": "x"}])
        t.finish_call(call, "ok", {"cost": 0.4, "prompt_tokens": 1, "completion_tokens": 1})
        current_pot.set(c)
    assert t._research_left == pytest.approx(3.0 - 0.4) and t.remaining == pytest.approx(20.0 - 0.4)


def test_more_lookups_stay_within_the_web_research_limit(client):
    t = shared(20.0, web=True, research_usd=3.0)
    with t.pot(ASTRA, "stage1", web=True) as a, t.pot(OPUS, "stage1", web=True):
        with t.pot(NEON, "stage1", web=True):
            pass
        assert t.top_up(a, 0.8) and a.remaining == pytest.approx(1.8)
        assert t._research_left == pytest.approx(0.2) and t.remaining == pytest.approx(17.2)
    assert t._research_left == pytest.approx(3.0)

    # What one leaves over may already have gone to a member that began late
    t = shared(20.0, web=True, research_usd=3.0)
    with t.pot(ASTRA, "stage1", web=True) as a:
        with t.pot(OPUS, "stage1", web=True):
            pass
        with t.pot(NEON, "stage1", web=True) as c:
            assert c.remaining == pytest.approx(1.5)
            assert not t.top_up(a, 0.6) and t.top_up(a, 0.5) and t._research_left == pytest.approx(0)


def test_a_profile_the_owner_chose_is_not_held_below_the_confirmation_amount(client):
    set_limits(client, per_request_limit_usd=25, daily_limit_usd=25, confirm_threshold_usd=5)
    ask_for = {"content": "Compare the two leases", "mode": "council", "investigation": "quick", "web": True, "approach": "independent"}
    conv = new_conversation(client)
    auto = client.post(f"/api/conversations/{conv}/estimate", json=ask_for).json()["estimate"]
    deep = client.post(f"/api/conversations/{conv}/estimate", json={**ask_for, "resources": "deep"}).json()["estimate"]
    assert auto["total_usd"] <= 5 < deep["total_usd"] <= 15


def test_a_consequential_question_asks_for_what_it_may_need(client):
    """It could be answered for less than the amount that needs a confirmation, but not investigated as far."""
    set_limits(client, per_request_limit_usd=25, daily_limit_usd=25, confirm_threshold_usd=5, research_daily_limit_usd=25)
    plan = client.post(f"/api/conversations/{new_conversation(client)}/estimate", json={
        "content": "Compare the two leases", "mode": "council", "investigation": "standard", "web": True, "approach": "independent"}).json()
    assert plan["resources"]["asked"] == "auto" and plan["resources"]["profile"] == "deep"
    assert plan["estimate"]["useful_usd"] <= 5 < plan["estimate"]["total_usd"] <= 15 and plan["requires_confirmation"]


# --- Sizes of texts ------------------------------------------------------------------------------------------------------

def test_a_table_of_numbers_never_costs_more_than_its_bound():
    """Checked against a real vocabulary that splits numbers into single digits, as some of the council's models do."""
    tokenizers = pytest.importorskip("tokenizers")
    import wordllama
    vocabulary = next(Path(wordllama.__file__).parent.glob("tokenizers/*tokenizer*.json"))
    count = lambda text: len(tokenizers.Tokenizer.from_file(str(vocabulary)).encode(text, add_special_tokens=False).ids)
    here = Path(__file__).parent.parent
    samples = {
        "numbers": "\n".join(",".join(f"{(i * 7919 + j * 104729) % 9999999 / 100:.2f}" for j in range(8)) for i in range(200)),
        "ledger": "\n".join(f"2026-0{i % 9 + 1}-{i % 28 + 1:02d},ACH {i * 982451653 % 10**10:010d},Fuel station #{i % 900},-{i * 37 % 900}.{i % 100:02d},USD" for i in range(200)),
        "json": json.dumps([{"id": i, "amount": i * 1.37, "ts": f"2026-05-{i % 28 + 1:02d}T10:15:00Z", "ok": True} for i in range(200)]),
        "keys": "\n".join(__import__("hashlib").sha256(str(i).encode()).hexdigest() for i in range(100)),
        "lock file": (here / "uv.lock").read_text()[:20000],
        "code": (here / "backend" / "spending.py").read_text()[:20000],
        "prose": (here / "DEPLOY.md").read_text()[:20000],
    }
    ratio = {name: estimates.estimate_tokens(text) * estimates.SAFETY_MARGIN / count(text) for name, text in samples.items()}
    assert all(r >= 1.0 for r in ratio.values()), ratio
    assert ratio["prose"] < 2 and ratio["code"] < 2, ratio  # generous, not wasteful
