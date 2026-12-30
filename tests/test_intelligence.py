"""Reasoning effort, intelligence profiles, routing, committees, migration."""

import json

import pytest
from fastapi.testclient import TestClient

from backend import config, intelligence, main, models_catalog, router, settings_store, spending
from conftest import (ballot,
    DEFAULT_CATALOG, PREFERRED, TITLE_MODEL, _reset_state, catalog_entry, events_of, new_conversation, new_key,
    set_catalog, set_limits,
)

ASTRA, OPUS, NEON = PREFERRED
Q = "Should we expand to a second city?"

# Prices found for the three models (USD per token) and the levels each documents
REAL = [
    catalog_entry(ASTRA, prompt="0.000008", completion="0.00004", efforts=["max", "xhigh", "high", "medium", "low"]),
    catalog_entry(OPUS, prompt="0.000004", completion="0.00002", efforts=["max", "xhigh", "high", "medium", "low"]),
    catalog_entry(NEON, prompt="0.000003", completion="0.000015", efforts=["xhigh", "high", "medium", "low"]),
    DEFAULT_CATALOG[-1],
]


@pytest.fixture
def shipped(provider):
    """A fresh installation exactly as shipped, with realistic prices."""
    _reset_state()
    set_catalog(REAL)
    c = TestClient(main.app)
    c.post("/login", data={"password": "test-password"}, follow_redirects=False)
    return c


def estimate(client, conv=None, **body):
    r = client.post(f"/api/conversations/{conv or new_conversation(client)}/estimate", json={"content": Q, **body})
    assert r.status_code == 200, r.text
    return r.json()


def run(client, conv=None, **body):
    r = client.post(f"/api/conversations/{conv or new_conversation(client)}/message/stream",
                    json={"content": Q, "idempotency_key": new_key(), "approved_max_usd": 100, **body})
    return events_of(r)


def efforts_sent(provider):
    return {r["model"]: (r.get("reasoning") or {}).get("effort") for r in provider.requests if r["model"] != TITLE_MODEL}


# --- Shipped defaults ---

def test_shipped_council_is_the_three_models_at_high_with_astra_chairing(shipped, provider):
    config_ = settings_store.get_active_config()
    assert config_["council_models"] == [ASTRA, OPUS, NEON] and config_["chairman_model"] == ASTRA
    assert set(config_["reasoning"].values()) == {"high"}
    run(shipped, mode="council")
    assert efforts_sent(provider) == {ASTRA: "high", OPUS: "high", NEON: "high"}


def test_default_council_fits_the_existing_limits_but_needs_confirmation(shipped):
    e = estimate(shipped, mode="council")
    limits = settings_store.get_spending_limits()
    assert (limits["confirm_threshold_usd"], limits["per_request_limit_usd"], limits["daily_limit_usd"],
            limits["monthly_limit_usd"]) == (1.0, 5.0, 5.0, 25.0)
    assert e["blocked"] is None and e["requires_confirmation"]
    assert e["estimate"]["required_usd"] < e["estimate"]["total_usd"] <= 5


def test_maximum_council_is_blocked_not_downgraded(shipped, provider):
    e = estimate(shipped, mode="council", profile="maximum")
    assert e["blocked"]["code"] == "per_request_limit"
    assert e["council"]["reasoning"][ASTRA] == "max"  # still shown as asked
    r = shipped.post(f"/api/conversations/{new_conversation(shipped)}/message", json={
        "content": Q, "idempotency_key": new_key(), "approved_max_usd": 100, "mode": "council", "profile": "maximum"})
    assert r.status_code == 402 and provider.requests == []


# --- Profiles and modes are independent ---

def test_single_neon_at_maximum_uses_its_highest_level_and_says_so(shipped, provider):
    e = estimate(shipped, mode="single", single_model=NEON, profile="maximum")
    detail = e["council"]["effort_detail"][NEON]
    assert detail["effort"] == "xhigh" and "highest level it offers" in detail["note"]
    assert e["blocked"] is None
    run(shipped, mode="single", single_model=NEON, profile="maximum")
    assert efforts_sent(provider) == {NEON: "xhigh"}


@pytest.mark.parametrize("profile,expected", [
    ("economy", "low"), ("balanced", "medium"), ("high", "high")])
def test_full_council_at_each_profile(shipped, provider, profile, expected):
    run(shipped, mode="council", profile=profile)
    assert set(efforts_sent(provider).values()) == {expected}


def test_estimate_shows_reasoning_share_and_rises_with_effort(shipped):
    totals = []
    for p in ("economy", "balanced", "high"):
        e = estimate(shipped, mode="single", single_model=OPUS, profile=p)["estimate"]
        assert 0 < e["reasoning_usd"] < e["total_usd"]
        totals.append(e["required_usd"])
    assert totals == sorted(totals) and len(set(totals)) == 3


def test_overrides_apply_question_then_project_then_council(shipped):
    pid = shipped.post("/api/projects", json={"name": "P"}).json()["id"]
    conv = shipped.post("/api/conversations", json={"project_id": pid}).json()["id"]
    effort = lambda **b: estimate(shipped, conv, mode="council", **b)["council"]["reasoning"]  # noqa: E731
    assert effort()[OPUS] == "high"
    shipped.patch(f"/api/projects/{pid}", json={"profile": "economy", "efforts": {NEON: "medium"}})
    assert effort() == {ASTRA: "low", OPUS: "low", NEON: "medium", "chairman": "low"}
    assert effort(profile="balanced", efforts={OPUS: "xhigh"}) == {
        ASTRA: "medium", OPUS: "xhigh", NEON: "medium", "chairman": "medium"}
    shipped.patch(f"/api/projects/{pid}", json={"profile": None, "efforts": {}})
    assert effort()[OPUS] == "high"


def test_chairman_can_have_its_own_effort_and_be_changed_per_question(shipped, provider):
    run(shipped, mode="council", profile="economy", efforts={"chairman": "medium"}, chairman=OPUS)
    chair = [r for r in provider.requests if r["messages"][-1]["content"].startswith("You are the Chairman")]
    assert [(r["model"], r["reasoning"]["effort"]) for r in chair] == [(OPUS, "medium")]


def test_saved_effort_must_be_supported_by_the_model(shipped):
    body = {"name": "N", "council_models": [NEON], "chairman_model": NEON, "reasoning": {NEON: "max"}}
    r = shipped.post("/api/configs", json=body)
    assert r.status_code == 422 and "xhigh" in r.json()["detail"]["message"]
    assert shipped.post("/api/configs", json={**body, "reasoning": {NEON: "xhigh"}}).status_code == 200


def test_unknown_levels_fall_back_to_documented_or_cautious_lists():
    set_catalog(DEFAULT_CATALOG)
    assert intelligence.supported_efforts(NEON) == (["low", "medium", "high", "xhigh"], "known")
    assert intelligence.supported_efforts("fail/broken")[1] == "assumed"
    assert intelligence.supported_efforts("x-ai/grok-9") == ([], "none")


# --- Automatic reasoning ---

HARD = ("Should we acquire a competitor for $2 million to expand? Analyze the strategic risk, the regulatory exposure, the "
        "market, the pricing and margins, and compare the trade-offs of integrating their dependencies long-term.")


def test_automatic_profile_follows_the_question(shipped):
    simple = estimate(shipped, content="What does EBITDA stand for?", mode="single", profile="auto")["council"]["auto_profile"]
    hard = estimate(shipped, content=HARD, mode="single", profile="auto")["council"]["auto_profile"]
    assert simple["profile"] == "economy" and hard["profile"] == "maximum"


def test_automatic_profile_steps_down_to_fit_limits_and_discloses_it(shipped):
    e = estimate(shipped, content=HARD, mode="council", profile="auto")
    chosen = e["council"]["auto_profile"]
    assert chosen["profile"] == "maximum" and chosen["used"] != "maximum"
    assert e["blocked"] is None
    assert any("there isn't enough money available for it" in w for w in e["warnings"])


# --- Cost bound details ---

def test_long_prompts_to_astra_are_bounded_at_the_higher_rate():
    set_catalog(REAL)
    price = spending.price_for(ASTRA)
    below, above = (spending.call_bound(price, n, 1000) for n in (272_000, 272_001))
    assert above > 1.9 * below


def test_output_cap_never_exceeds_the_models_maximum():
    entry = {**catalog_entry(NEON), "top_provider": {"max_completion_tokens": 9000}}
    set_catalog([entry])
    assert spending.output_cap(settings_store.get_spending_limits(), "stage1", "high", NEON) == 9000


def test_provider_reason_is_shown_when_access_is_refused(client, provider):
    provider.behaviour[ASTRA] = "http403"
    events = run(client, mode="council")
    done = next(e for e in events if e["type"] == "stage1_complete")
    assert done["failed_models"] == [ASTRA]
    assert "not approved" in done["failure_reasons"][ASTRA] and "account access" in done["failure_reasons"][ASTRA]
    assert {r["model"] for r in provider.requests} <= {*PREFERRED, TITLE_MODEL}  # nothing swapped in


def test_truncated_answers_are_flagged(client, provider):
    provider.behaviour[OPUS] = "truncated"
    events = run(client, mode="comparison")
    answers = next(e for e in events if e["type"] == "stage1_complete")["data"]
    assert [a["model"] for a in answers if a.get("truncated")] == [OPUS]


# --- Several seats for one model ---

def test_same_model_can_hold_several_seats_with_different_roles(client, provider):
    committee = [{"model": OPUS, "role": "technical-architect"}, {"model": OPUS, "role": "devils-advocate"},
                 {"model": NEON, "role": "research-analyst"}]
    events = run(client, mode="council", committee=committee, efforts={f"{OPUS}#2": "low"})
    answers = next(e for e in events if e["type"] == "stage1_complete")["data"]
    assert [(a["model"], a["perspective"]["id"]) for a in answers] == [
        (OPUS, "technical-architect"), (f"{OPUS}#2", "devils-advocate"), (NEON, "research-analyst")]
    assert all("#" not in r["model"] for r in provider.requests)
    assert next(e for e in events if e["type"] == "stage2_complete")["metadata"]["label_to_model"][answers[1]["label"]] == f"{OPUS}#2"
    cost = next(e for e in events if e["type"] == "cost")["data"]
    assert {c["model"] for c in cost["calls"]} <= {OPUS, NEON, ASTRA, TITLE_MODEL}


def test_large_committee_is_priced_and_limited(client):
    e = estimate(client, mode="council", committee=[{"model": NEON}] * 12)
    assert len(e["council"]["council_models"]) == 12
    assert e["requires_confirmation"] or e["blocked"]
    r = client.post(f"/api/conversations/{new_conversation(client)}/estimate",
                    json={"content": Q, "mode": "council", "committee": [{"model": NEON}] * 17})
    assert r.status_code == 422


def test_saved_council_accepts_numbered_seats(client):
    body = {"name": "Twins", "council_models": [OPUS, f"{OPUS}#2"], "chairman_model": ASTRA,
            "perspectives": {f"{OPUS}#2": "devils-advocate"}}
    assert client.post("/api/configs", json=body).status_code == 200


# --- Routing ---

@pytest.mark.parametrize("text,mode,model,role", [
    ("Research this thoroughly: airport pickup permits.", "research", None, None),
    ("Have Gemini investigate this independently.", "research", NEON, None),
    ("Ask Opus whether this architecture makes sense.", "single", OPUS, None),
    ("Have Astra challenge this business model.", "single", ASTRA, "devils-advocate"),
    ("Convene the full Council.", "council", None, None),
    ("Give me the strongest opposing argument.", "single", ASTRA, "devils-advocate"),
    ("Brainstorm without criticizing ideas yet.", "brainstorm", None, None),
    ("Evaluate this from the driver's perspective.", "single", ASTRA, "driver-advocate"),
    ("Investigate what we may have overlooked.", "research", None, None),
    ("Compare the models on this question.", "comparison", None, None),
    ("What is the difference between an LLC and an S corporation?", "single", ASTRA, None),
    ("What does the airport charge per pickup?", "single", NEON, None),  # facts to look up
    ("What is the current price of a Tesla Model Y?", "single", NEON, None),
    ("Do we need a permit for airport pickups?", "single", ASTRA, None),  # the law takes judgement too
    ("Why does this database deploy fail?", "single", OPUS, None),
    # Weighty in plain words
    ("Should I fire my operations manager?", "council", None, None),
    ("Should we shut down the Austin branch?", "council", None, None),
    ("Is it a good idea to give my cofounder 50% equity?", "council", None, None),
    ("A driver hit a pedestrian last night. What should I say to the press and to the family?", "council", None, None),
    ("Should we let drivers set their own fares?", "council", None, None),
    ("Develop a national standard for accessible airport transfers.", "council", None, None),
    ("Should we open a depot in Tampa or Orlando?", "council", None, None),
    ("Is it worth adding a second location?", "council", None, None),
    ("Should we outsource dispatch?", "council", None, None),
    # ... and light ones
    ("Should I tip $5?", "single", ASTRA, None),
    ("Which font should we use for the logo?", "single", ASTRA, None),
    ("Should we serve coffee at the meeting?", "single", ASTRA, None),
    ("How do I start a car with a flat battery?", "single", ASTRA, None),
    ("Convert 45 miles to kilometres.", "single", ASTRA, None),
])
def test_natural_language_routing(text, mode, model, role):
    settings = settings_store._seed()
    r = router.route(text, settings["configs"][0], settings["specialists"], settings_store.default_perspectives())
    assert (r["mode"], r["model"], r["role"]) == (mode, model, role), r


@pytest.mark.parametrize("text", [
    "¿Deberíamos aceptar la inversión de dos millones de dólares por el 30% de la empresa?",
    "Sollen wir unsere Fahrer als Angestellte oder Selbstständige beschäftigen?", "我们应该现在出售公司吗？"])
def test_importance_is_not_guessed_in_other_languages(client, text):
    council = estimate(client, content=text, mode="auto")["council"]
    assert council["mode"] == "single" and "only be judged automatically in English" in council["routing"]["reason"]
    assert router.needs_web(text)  # it can look things up and find out for itself


@pytest.mark.parametrize("text", ["Fix: el mapa no carga", "Should we expand to Los Angeles and La Jolla?", "EBITDA?", "What does 'je ne sais quoi' mean in the brief?"])
def test_english_with_foreign_names_is_english(text):
    assert intelligence.is_english(text)


def test_material_that_is_not_connected_is_not_sent_for_examination(client):
    text = "Review our repository and tell me whether the dispatch code retries failed payments."
    alone = estimate(client, content=text, mode="auto")["council"]
    assert alone["mode"] == "single" and "No document or repository is connected" in alone["routing"]["reason"]
    pid = client.post("/api/projects", json={"name": "Fleet"}).json()["id"]
    client.post(f"/api/projects/{pid}/documents", files={"file": ("dispatch.md", b"Dispatch retries twice.")})
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    linked = estimate(client, conv, content=text, mode="auto")["council"]
    assert linked["mode"] == "council" and "No document" not in linked["routing"]["reason"]


def test_one_member_always_answers_without_a_role():
    settings, roles = settings_store._seed(), settings_store.default_perspectives()
    text, members = "Should we sign the airport contract, given the regulations?", settings["configs"][0]["council_models"]
    given = router.pick_roles(text, members, roles, general=ASTRA)
    assert ASTRA not in given and len(given) == 2 and "devils-advocate" in given.values()
    assert len(router.pick_roles(text, members, roles, general="other/model")) == 2
    assert router.pick_roles(text, members[:2], roles, general=ASTRA) == {}


def test_routing_spends_little_on_simple_and_more_on_consequential_questions(client):
    simple = estimate(client, content="What is a franchise?", mode="auto")
    assert simple["council"]["mode"] == "single" and simple["council"]["routing"]["reason"]
    assert estimate(client, content=HARD, mode="auto")["council"]["mode"] == "council"


def test_a_chosen_mode_is_never_overridden(client):
    e = estimate(client, content="Convene the full council and research this", mode="single")
    assert e["council"]["mode"] == "single" and e["council"]["routing"] is None


# --- Brainstorm, rounds, follow-ups ---

def test_brainstorm_generates_without_ranking_and_can_be_developed(client, provider):
    conv = new_conversation(client)
    events = run(client, conv, mode="brainstorm")
    assert not any(e["type"].startswith("stage2") for e in events)
    first = [r for r in provider.requests if r["messages"][0]["role"] == "system"]
    assert all("Do not criticise" in r["messages"][0]["content"] for r in first)
    r = client.post(f"/api/conversations/{conv}/rounds/estimate", json={"kind": "rebuttal"})
    assert r.status_code == 409
    preview = client.post(f"/api/conversations/{conv}/rounds/estimate", json={"kind": "develop"}).json()
    done = events_of(client.post(f"/api/conversations/{conv}/rounds/stream", json={
        "kind": "develop", "idempotency_key": new_key(), "approved_max_usd": preview["estimate"]["total_usd"]}))
    assert any(e["type"] == "round_complete" for e in done)


def test_minority_round_develops_the_least_favoured_answer(client, provider):
    conv = new_conversation(client)
    provider.responder = lambda b: (ballot(b["messages"][-1]["content"], lambda text: OPUS in text)
                                    if b["messages"][-1]["content"].startswith("You are an independent reviewer") else None)
    events = run(client, conv, mode="extended")
    least = next(a["label"] for e in events if e["type"] == "stage1_complete" for a in e["data"] if a["model"] == OPUS)
    provider.requests.clear()
    events = events_of(client.post(f"/api/conversations/{conv}/rounds/stream", json={
        "kind": "minority", "idempotency_key": new_key(), "approved_max_usd": 100}))
    assert next(e for e in events if e["type"] == "round_complete")["data"]["minority"] == least
    assert f"The position in {least} was the least favoured" in provider.requests[0]["messages"][-1]["content"]


def test_follow_up_sees_earlier_answer_without_identities(client, provider):
    conv = new_conversation(client)
    run(client, conv, mode="council")
    provider.requests.clear()
    e = estimate(client, conv, content="And in winter?", mode="single")
    run(client, conv, content="And in winter?", mode="single")
    system = provider.requests[0]["messages"][0]["content"]
    assert Q in system and "EARLIER IN THIS CONVERSATION" in system
    alone = estimate(client, conv, content="And in winter?", mode="single", include_history=False)
    assert e["estimate"]["required_usd"] > alone["estimate"]["required_usd"]


# --- Migration of saved settings ---

def test_existing_settings_gain_an_offer_but_nothing_is_changed(provider):
    _reset_state()
    mine = {"id": "abc", "name": "Mine", "council_models": ["anthropic/claude-opus-5.5"],
            "chairman_model": "google/gemini-4-argon", "reasoning": {"anthropic/claude-opus-5.5": "medium"}}
    roles = [p for p in settings_store.default_perspectives() if p["id"] == "devils-advocate"]
    old = {"version": 1, "active_config_id": "abc", "configs": [mine], "ui": {"theme": "dark"}, "perspectives": roles,
           "spending": {"daily_limit_usd": 3.0}}
    with open(config.SETTINGS_PATH, "w") as f:
        json.dump(old, f)
    now = settings_store.load()
    assert now["active_config_id"] == "abc"
    kept = next(c for c in now["configs"] if c["id"] == "abc")
    assert {k: kept[k] for k in mine} == mine
    offered = next(c for c in now["configs"] if c["id"] == now["offer"]["config_id"])
    assert set(offered["council_models"]) == set(PREFERRED)
    assert now["spending"]["daily_limit_usd"] == 3.0 and now["ui"]["default_mode"] == "council"
    ids = [p["id"] for p in now["perspectives"]]
    assert "chief-of-staff" in ids and "driver-advocate" not in ids  # deleted built-ins stay deleted
    with open(config.SETTINGS_PATH + ".v1.bak") as f:
        assert json.load(f) == old
    settings_store.activate_config(offered["id"])
    assert "offer" not in settings_store.load() and len(settings_store.load()["configs"]) == 2
    assert models_catalog.get_model("nothing/here") is None
