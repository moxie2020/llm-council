"""How money is given to an assignment: profiles, limits per assignment, one-time approvals, external assistants."""

import asyncio

import pytest

from backend import agents, estimates, intelligence, settings_store, spending
from conftest import PREFERRED, TITLE_MODEL, catalog_entry, events_of, new_conversation, new_key, set_catalog, set_limits, submit

ASTRA, OPUS, NEON = PREFERRED
Q = "Is this pricing model sound?"
ROOMY = {"per_request_limit_usd": 25, "daily_limit_usd": 25, "monthly_limit_usd": 50, "confirm_threshold_usd": 5, "research_daily_limit_usd": 25}


def estimate(client, conv=None, **body):
    r = client.post(f"/api/conversations/{conv or new_conversation(client)}/estimate", json={"content": Q, "mode": "council", **body})
    assert r.status_code == 200, r.text
    return r.json()


def send(client, conv=None, approve=100, **body):
    return client.post(f"/api/conversations/{conv or new_conversation(client)}/message/stream", json={
        "content": Q, "mode": "council", "idempotency_key": new_key(), "approved_max_usd": approve, **body})


def costs(client, conv):
    return client.get(f"/api/conversations/{conv}").json()["costs"]


# --- Profiles ---------------------------------------------------------------------------------------

def test_a_profile_is_authority_to_spend_and_what_is_not_used_comes_back(client):
    set_limits(client, **ROOMY)
    seen = {p: estimate(client, resources=p, efforts={m: "high" for m in PREFERRED}) for p in ("balanced", "deep", "exceptional")}
    for profile, amount in (("balanced", 5), ("deep", 15), ("exceptional", 25)):
        r = seen[profile]["resources"]
        assert r["profile"] == profile and r["allows_usd"] == amount and r["authorised_usd"] == seen[profile]["estimate"]["total_usd"] <= amount
    # The steps, the members and how hard they think stay the same: only what they may use differs
    assert len({s["estimate"]["required_usd"] for s in seen.values()}) == 1
    assert seen["balanced"]["council"]["reasoning"] == seen["exceptional"]["council"]["reasoning"]

    conv = new_conversation(client)
    events_of(send(client, conv, resources="deep"))
    [run] = costs(client, conv)
    assert run["reserved_usd"] > 10 * run["totals"]["total"] > 0
    assert spending.limit_status()["day_spent_usd"] == pytest.approx(run["totals"]["total"])


def test_the_automatic_profile_follows_the_question_and_grows_only_to_cover_its_steps(client):
    set_limits(client, **ROOMY)
    assert estimate(client, mode="single", content="What is a franchise?")["resources"]["profile"] == "economy"
    big = estimate(client, content="Should we acquire our largest competitor for $3 million? Investigate the market, the legal exposure and the "
                                   "long-term risk, and weigh the trade-offs of building instead.")
    assert big["resources"]["profile"] == "exceptional" and big["resources"]["reason"]
    set_limits(client, resource_economy_usd=0.2)
    grown = estimate(client, mode="single", single_model=OPUS, content="What is a franchise?", efforts={OPUS: "max"})
    assert grown["resources"]["profile"] == "balanced" and "would not cover its steps" in grown["resources"]["reason"]


def test_a_profile_the_owner_chose_is_not_stretched(client, provider):
    set_limits(client, **ROOMY)
    r = estimate(client, resources="economy", efforts={m: "high" for m in PREFERRED})
    assert r["blocked"]["code"] == "resource_profile" and "Choose a larger profile" in r["blocked"]["message"]
    assert send(client, resources="economy", efforts={m: "high" for m in PREFERRED}).status_code == 402 and provider.requests == []


def test_more_money_is_suggested_only_with_what_it_would_buy(client):
    set_limits(client, **ROOMY)
    ask = dict(content="Research diesel prices", web=True, investigation="deep", approach="hybrid", resources="balanced")
    plenty = estimate(client, **{**ask, "resources": "exceptional"})["estimate"]
    assert plenty["required_usd"] * 1.2 < plenty["useful_usd"]
    set_limits(client, resource_balanced_usd=round(plenty["required_usd"] * 1.02, 2))
    tight = estimate(client, **ask)
    more = tight["resources"]["more"]
    assert more["usd"] > tight["estimate"]["total_usd"] and "more searches" in more["gains"] and more["profile"] in ("deep", "exceptional")
    assert estimate(client, mode="single", content="What is a franchise?")["resources"]["more"] is None


def test_profile_amounts_can_be_changed_but_stay_in_order(client):
    set_limits(client, resource_economy_usd=0.5, resource_balanced_usd=3)
    assert estimate(client, resources="balanced")["resources"]["allows_usd"] == 3
    assert client.put("/api/spending/limits", json={"resource_deep_usd": 2}).status_code == 422


def test_the_settings_screen_can_send_back_what_it_was_given(client):
    limits = client.get("/api/spending").json()["limits"]
    r = client.put("/api/spending/limits", json=limits)
    assert r.status_code == 200 and r.json() == limits
    # No separate daily part for assistants is a value of its own
    assert client.put("/api/spending/limits", json={"autonomous_daily_usd": 1}).json()["autonomous_daily_usd"] == 1
    assert client.put("/api/spending/limits", json={"autonomous_daily_usd": None}).json()["autonomous_daily_usd"] is None


def test_budget_and_approach_can_be_set_per_project_and_cleared_again(client):
    set_limits(client, **ROOMY)
    project = client.post("/api/projects", json={"name": "Fleet"}).json()["id"]
    client.post(f"/api/projects/{project}/documents", files={"file": ("tyres.txt", b"Tyres last 40000 miles on our vans.\n" * 40, "text/plain")})
    conv = client.post("/api/conversations", json={"project_id": project}).json()["id"]
    r = client.patch(f"/api/projects/{project}", json={"resources": "deep", "approach": "independent", "investigation": "standard"})
    assert r.status_code == 200, r.text
    e = estimate(client, conv, content="Which tyres should we buy?")["council"]
    assert e["resources"]["profile"] == "deep" and e["research"]["approach"] == "independent" and e["research"]["tier"] == "standard"
    own = estimate(client, conv, content="Which tyres should we buy?", resources="balanced", approach="hybrid", investigation="quick")["council"]
    assert own["resources"]["profile"] == "balanced" and own["research"]["approach"] == "hybrid" and own["research"]["tier"] == "quick"
    cleared = client.patch(f"/api/projects/{project}", json={"resources": None, "approach": "auto", "investigation": "auto"}).json()
    assert cleared["resources"] is None and cleared["approach"] == "auto"
    assert estimate(client, conv, content="Which tyres should we buy?")["council"]["resources"]["asked"] == "auto"


# --- One assignment, however many requests it takes ----------------------------------------------------

def test_going_on_with_an_assignment_shares_its_limit(client, provider):
    provider.costs = {m: 0.05 for m in PREFERRED}
    conv = new_conversation(client)
    events_of(send(client, conv))
    [first] = costs(client, conv)
    needed = estimate(client, conv, continues=first["run_id"])["estimate"]["required_usd"]
    set_limits(client, per_request_limit_usd=round(first["totals"]["total"] + needed - 0.01, 2))
    assert estimate(client, conv)["blocked"] is None                                  # a new question
    blocked = estimate(client, conv, continues=first["run_id"])
    assert blocked["blocked"]["code"] == "per_request_limit" and "used" in blocked["blocked"]["message"]
    assert send(client, conv, continues=first["run_id"]).status_code == 402
    set_limits(client, per_request_limit_usd=5)
    events_of(send(client, conv, continues=first["run_id"]))
    assert {r["assignment_id"] for r in costs(client, conv)} == {first["run_id"]}


def test_confirmation_counts_the_whole_assignment(client, provider):
    provider.costs = {m: 0.12 for m in PREFERRED}
    conv = new_conversation(client)
    events_of(send(client, conv))
    [first] = costs(client, conv)
    assert first["totals"]["total"] > 0.5
    assert estimate(client, conv)["requires_confirmation"] is False
    assert estimate(client, conv, continues=first["run_id"])["requires_confirmation"] is True


def test_only_runs_of_this_conversation_can_be_continued(client):
    mine, other = new_conversation(client), new_conversation(client)
    events_of(send(client, other))
    r = estimate(client, mine, continues=costs(client, other)[0]["run_id"])
    assert r["blocked"]["code"] == "unknown_assignment"


# --- Exceptions ------------------------------------------------------------------------------------------

EXPENSIVE = {"efforts": {**{m: "xhigh" for m in PREFERRED}, "chairman": "max"}}


def test_a_one_time_approval_goes_above_the_limits_once_and_never_above_its_amount(client, provider):
    set_limits(client, per_request_limit_usd=0.5, daily_limit_usd=0.6)
    off = estimate(client, **EXPENSIVE)
    assert off["blocked"]["code"] == "per_request_limit" and off["exception"] is None       # turned off, as delivered
    assert send(client, exception_usd=20, **EXPENSIVE).json()["detail"]["code"] == "exceptions_off"

    set_limits(client, exceptions_enabled=True)
    offer = estimate(client, **EXPENSIVE)["exception"]
    assert offer["usd"] >= off["estimate"]["required_usd"] and len(offer["exceeds"]) == 2   # says which limits it would exceed
    assert send(client, **EXPENSIVE).status_code == 402 and provider.requests == []         # an offer approves nothing

    preview = estimate(client, exception_usd=offer["usd"], **EXPENSIVE)
    assert preview["blocked"] is None and preview["exception"]["approved"] and preview["requires_confirmation"] is True
    assert preview["estimate"]["total_usd"] <= offer["usd"]
    assert send(client, exception_usd=offer["usd"], approve=None, **EXPENSIVE).json()["detail"]["code"] == "confirmation_required"
    conv = new_conversation(client)
    events_of(send(client, conv, exception_usd=offer["usd"], **EXPENSIVE))
    [run] = costs(client, conv)
    assert run["exception_usd"] == offer["usd"] and run["reserved_usd"] <= offer["usd"]
    # It covered one run. The next one is held to the limits again
    assert send(client, **EXPENSIVE).json()["detail"]["code"] == "per_request_limit"
    assert client.get("/api/settings").json()["spending"]["per_request_limit_usd"] == 0.5


def test_an_exception_must_be_large_enough_and_has_a_ceiling(client):
    set_limits(client, per_request_limit_usd=0.5, exceptions_enabled=True)
    small = estimate(client, exception_usd=0.6, **EXPENSIVE)
    assert small["blocked"]["code"] == "exception_too_small"
    r = client.post(f"/api/conversations/{new_conversation(client)}/estimate", json={"content": Q, "exception_usd": 5000})
    assert r.status_code == 422


# --- Estimates against what happens ---------------------------------------------------------------------

def test_the_usual_cost_learns_from_finished_runs_but_never_changes_what_is_reserved(client, provider):
    before = estimate(client)["estimate"]
    assert before["typical_runs"] == 0
    provider.costs = {m: before["typical_usd"] / 14 for m in PREFERRED}  # really half of what was guessed
    for _ in range(spending.LEARN_AFTER):
        events_of(submit(client, new_conversation(client), content=Q))
    after = estimate(client)["estimate"]
    assert after["typical_runs"] == spending.LEARN_AFTER and after["typical_usd"] < before["typical_usd"] * 0.8
    assert (after["required_usd"], after["total_usd"]) == (before["required_usd"], before["total_usd"])
    accuracy = client.get("/api/spending").json()["accuracy"]
    assert accuracy["runs"] == spending.LEARN_AFTER and accuracy["actual_usd"] < accuracy["approved_usd"] and accuracy["over_approved"] == 0


def test_steps_in_a_row_are_not_reserved_as_if_everything_went_wrong_at_once():
    """Every step can pay for its worst case, but the worst cases of steps that follow each other don't add up."""
    from conftest import DEFAULT_CATALOG, set_catalog
    set_catalog(DEFAULT_CATALOG)
    e = asyncio.run(estimates.estimate_run(Q, PREFERRED, ASTRA, {}, include_title=False))
    worst = sum(i["max_cost_usd"] for i in e["items"])
    assert e["required_usd"] < worst and all(e["required_usd"] >= sum(i["max_cost_usd"] for i in e["items"] if i["stage"] == s)
                                             for s in ("stage1", "stage2", "stage3"))


# --- External assistants ------------------------------------------------------------------------------------

@pytest.fixture
def assistant(client):
    set_limits(client, **ROOMY, autonomous_per_assignment_usd=2, autonomous_monthly_usd=15)
    made = client.post("/api/agents", json={"name": "Coder", "scopes": ["consult"], "per_request_usd": 5, "daily_usd": 25, "monthly_usd": 50}).json()
    return agents.get(made["id"])


def reserve_for(agent, assignment, usd, conversation=None):
    return spending.reserve(conversation or new_key(), new_key(), {"total_usd": usd}, None, "t", source=f"agent:{agent['id']}", agent_budget=agent,
                            assignment_id=assignment)


def test_splitting_an_assignment_does_not_get_round_its_limit(assistant):
    first = reserve_for(assistant, None, 1.5)
    with pytest.raises(spending.SpendingBlocked) as e:
        reserve_for(assistant, first, 0.6)
    assert e.value.code == "autonomous_assignment_limit"
    reserve_for(assistant, None, 1.9)  # another assignment


def test_requests_that_belong_together_are_recognised(client, assistant):
    def consult(name, question):
        assignment, conversation = agents.assignment(assistant, None, name, question), new_key()
        reserve_for(assistant, assignment, 0.01, conversation)
        agents.record(assistant, "ask_model", "started", question, conversation)
        return assignment
    first = consult("checkout-redesign", "Should checkout use one page or three?")
    assert consult("checkout-redesign", "What about the payment step?") == first
    # Another name, but almost the same question
    assert consult("other", "Should checkout use one page or three pages?") == first
    pricing = consult("pricing", "How should enterprise seats be priced next year?")
    unnamed = consult(None, "Which cache size suits the parser?")
    assert len({first, pricing, unnamed}) == 3 and consult(None, "Is the retry loop in the uploader safe?") == unnamed


def test_the_monthly_allowance_is_shared_by_all_assistants_and_part_of_the_overall_budget(client, assistant):
    set_limits(client, monthly_limit_usd=10, daily_limit_usd=10)
    for _ in range(4):
        reserve_for(assistant, None, 2)
    reserve_for(assistant, None, 1.9)
    with pytest.raises(spending.SpendingBlocked) as e:
        reserve_for(assistant, None, 0.5)
    assert e.value.code == "daily_limit"  # the owner's overall limits come first
    set_limits(client, monthly_limit_usd=100, daily_limit_usd=100)
    for _ in range(2):
        reserve_for(assistant, None, 2)
    with pytest.raises(spending.SpendingBlocked) as e:
        reserve_for(assistant, None, 1.2)
    assert e.value.code == "autonomous_monthly_limit"


@pytest.mark.parametrize("missing", ["autonomous_per_assignment_usd", "autonomous_monthly_usd"])
def test_both_amounts_are_needed_before_an_assistant_may_spend(client, assistant, missing):
    set_limits(client, **{missing: 0})
    with pytest.raises(spending.SpendingBlocked) as e:
        reserve_for(assistant, None, 0.01)
    assert e.value.code == "autonomous_disabled"


def test_an_assistant_can_neither_confirm_nor_approve_exceptions(client, assistant):
    set_limits(client, confirm_threshold_usd=0.5, exceptions_enabled=True)
    with pytest.raises(spending.SpendingBlocked) as e:
        reserve_for(assistant, None, 0.6)
    assert e.value.code == "owner_approval_required"
    with pytest.raises(spending.SpendingBlocked) as e:
        spending.reserve("c", new_key(), {"total_usd": 0.1}, 100, "t", source=f"agent:{assistant['id']}", agent_budget=assistant, exception_usd=50)
    assert e.value.code == "owner_approval_required"


# --- Judging what a question needs ----------------------------------------------------------------------------

def test_short_but_weighty_questions_are_recognised():
    weigh = lambda q: intelligence.stakes(intelligence.assess(q))  # noqa: E731
    assert weigh("Should we acquire our largest competitor?") >= 3
    assert weigh("Is it legal to classify our drivers as contractors, and what would it cost us if we are wrong?") >= 4
    assert weigh("What is a good name for a blue button?") == 0
    assert settings_store.get_spending_limits()["autonomous_monthly_usd"] >= 0


def test_the_usual_cost_includes_the_lookups_a_run_will_make(client):
    """It may exceed what must be reserved at least, never what is approved; and less independent research is cheaper."""
    set_catalog([catalog_entry(m, prompt="0.000004", completion="0.00002", efforts=["low", "medium", "high"]) for m in PREFERRED]
                + [catalog_entry(TITLE_MODEL, prompt="0.0000001", completion="0.0000004")])
    set_limits(client, confirm_threshold_usd=5, per_request_limit_usd=100, daily_limit_usd=100, monthly_limit_usd=100,
               research_daily_limit_usd=100, resource_exceptional_usd=100)
    conv = new_conversation(client)

    def cost(approach, depth, **more):
        r = client.post(f"/api/conversations/{conv}/estimate", json={
            "content": "Which depot should close?", "mode": "council", "profile": "high", "web": True, "approach": approach,
            "investigation": depth, "resources": "exceptional", **more}).json()
        return r["estimate"]

    for depth in ("quick", "standard", "deep"):
        found = {a: cost(a, depth) for a in ("economical", "hybrid", "independent")}
        for e in found.values():
            assert e["typical_usd"] <= e["total_usd"] and e["typical_usd"] <= e["useful_usd"]
            assert sum(m["typical_usd"] for m in e["by_model"]) == pytest.approx(e["typical_usd"], abs=1e-4)
        if depth != "quick":
            assert found["economical"]["typical_usd"] < found["hybrid"]["typical_usd"] < found["independent"]["typical_usd"] or (
                found["independent"]["typical_usd"] == pytest.approx(found["independent"]["total_usd"], rel=0.01))
    deep = cost("independent", "deep")
    assert deep["typical_usd"] > deep["required_usd"]  # it would go on looking while there is money
