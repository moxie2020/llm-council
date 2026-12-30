"""Operating modes, perspectives, structured chairman, dissent record and extended rounds."""

import asyncio
import json

import pytest

from backend import council, main, settings_store, spending, voting
from backend.config import TITLE_MODEL

from conftest import PREFERRED, ballot, events_of, new_conversation, new_key, set_limits

CHAIR = PREFERRED[0]
SECTIONS = [title for title, _ in council.CHAIRMAN_SECTIONS]
FULL_SYNTHESIS = "\n\n".join(f"## {t}\nText for {t}." for t in SECTIONS)


def kind_of(body):
    """Which step a mocked request belongs to, from its prompt."""
    text = body["messages"][-1]["content"]
    if "Title:" in text:
        return "title"
    if text.startswith("You are the Chairman"):
        return "round_synthesis" if "DELIBERATION ROUNDS" in text else "stage3"
    if text.startswith("You are an independent reviewer"):
        return "stage2"
    if "REBUTTAL round" in text:
        return "rebuttal"
    if "RECONSIDERATION round" in text:
        return "reconsideration"
    return "stage1"


def by_kind(provider, kind):
    return [r for r in provider.requests if kind_of(r) == kind]


def structured_chair(provider, chair_text=FULL_SYNTHESIS):
    """Chairman returns the given text; evaluators rank A > B > C; members answer plainly."""
    def respond(body):
        k = kind_of(body)
        if k in ("stage3", "round_synthesis"):
            return chair_text
        if k == "stage2":
            return ballot(body["messages"][-1]["content"])
        if k == "reconsideration":
            return "POSITION: CHANGED\nResponse B's cost argument persuaded me."
        if k == "rebuttal":
            return "I concede the pricing point but maintain the rest."
        if k == "stage1":
            return "An independent answer."  # no model names, so anonymity can be checked
        return None
    provider.responder = respond


def send(client, conv_id, mode, content="Should we expand to a second city?", approve=None, single_model=None, key=None):
    body = {"content": content, "idempotency_key": key or new_key(), "mode": mode}
    if approve is not None:
        body["approved_max_usd"] = approve
    if single_model:
        body["single_model"] = single_model
    return client.post(f"/api/conversations/{conv_id}/message/stream", json=body)


def estimate(client, conv_id, mode, single_model=None, content="Should we expand to a second city?"):
    body = {"content": content, "mode": mode}
    if single_model:
        body["single_model"] = single_model
    r = client.post(f"/api/conversations/{conv_id}/estimate", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def conversation(client, conv_id):
    return client.get(f"/api/conversations/{conv_id}").json()


def assistant(client, conv_id):
    return conversation(client, conv_id)["messages"][-1]


def stages(estimate_json):
    return {i["stage"] for i in estimate_json["estimate"]["items"]}


# --- Modes ------------------------------------------------------------------

def test_single_mode_calls_only_the_selected_model(client, provider):
    conv = new_conversation(client)
    est = estimate(client, conv, "single", PREFERRED[1])
    assert stages(est) == {"stage1", "title"}
    assert {i["model"] for i in est["estimate"]["items"]} == {PREFERRED[1], TITLE_MODEL}

    events = events_of(send(client, conv, "single", single_model=PREFERRED[1]))
    types = [e["type"] for e in events]
    assert "stage2_start" not in types and "stage3_start" not in types
    assert types[-1] == "complete"
    assert sorted(r["model"] for r in provider.requests) == sorted([PREFERRED[1], TITLE_MODEL])

    msg = assistant(client, conv)
    assert msg["mode"] == "single"
    assert [r["model"] for r in msg["stage1"]] == [PREFERRED[1]]
    assert msg["stage2"] == [] and msg["stage3"] is None
    run = conversation(client, conv)["costs"][0]
    assert run["kind"] == "single"
    assert {c["stage"] for c in run["calls"]} == {"stage1", "title"}


def test_single_mode_defaults_to_the_chairman(client, provider):
    conv = new_conversation(client)
    events_of(send(client, conv, "single"))
    assert [r["model"] for r in by_kind(provider, "stage1")] == [CHAIR]


def test_single_mode_unknown_model_is_refused_without_substitution(client, provider):
    conv = new_conversation(client)
    est = estimate(client, conv, "single", "nobody/missing-model")
    assert est["blocked"]["code"] == "model_unavailable"
    r = send(client, conv, "single", single_model="nobody/missing-model")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "model_unavailable"
    assert provider.requests == []
    assert conversation(client, conv)["messages"] == []


def test_comparison_mode_has_no_peer_review_or_synthesis(client, provider):
    conv = new_conversation(client)
    est = estimate(client, conv, "comparison")
    assert stages(est) == {"stage1", "title"}

    events = events_of(send(client, conv, "comparison"))
    assert not any(e["type"] in ("stage2_start", "stage3_start") for e in events)
    assert by_kind(provider, "stage2") == [] and by_kind(provider, "stage3") == []
    assert sorted(r["model"] for r in by_kind(provider, "stage1")) == sorted(PREFERRED)
    msg = assistant(client, conv)
    assert msg["mode"] == "comparison" and len(msg["stage1"]) == 3 and msg["stage3"] is None


def test_modes_are_estimated_in_increasing_cost(client):
    conv = new_conversation(client)
    for figure in ("typical_usd", "room_usd"):
        cost = {m: estimate(client, conv, m)["estimate"][figure] for m in ("single", "comparison", "council", "extended")}
        assert cost["single"] < cost["comparison"] < cost["council"] == cost["extended"]
    needed = {m: estimate(client, conv, m)["estimate"]["required_usd"] for m in ("single", "comparison", "council")}
    assert needed["single"] < needed["comparison"] <= needed["council"]


def test_stage1_answers_are_independent(client, provider):
    conv = new_conversation(client)
    events_of(send(client, conv, "council", content="Q?"))
    stage1 = by_kind(provider, "stage1")
    assert len(stage1) == 3
    for body in stage1:
        # Only the rules and the question: no other model's answer
        assert [m["role"] for m in body["messages"]] == ["system", "user"]
        assert body["messages"][1]["content"] == "Q?"
        assert "answer from" not in json.dumps(body["messages"])


def test_full_council_requires_structured_chairman_synthesis(client, provider):
    structured_chair(provider)
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))

    prompt = by_kind(provider, "stage3")[0]["messages"][-1]["content"]
    for title in SECTIONS:
        assert f"## {title}" in prompt
    assert "Consensus is not proof" in prompt
    assert "Never fabricate evidence" in prompt
    assert "Preserve dissent" in prompt
    assert "final decision authority" in prompt

    msg = assistant(client, conv)
    assert msg["mode"] == "council"
    assert msg["stage3"]["missing_sections"] == []
    assert msg["stage3"]["model"] == CHAIR


def test_missing_chairman_sections_are_flagged_not_retried(client, provider):
    structured_chair(provider, chair_text="## Executive recommendation\nDo it.")
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    assert len(by_kind(provider, "stage3")) == 1
    missing = assistant(client, conv)["stage3"]["missing_sections"]
    assert "Strongest dissenting argument" in missing and "Executive recommendation" not in missing


def test_original_answers_and_evaluations_are_persisted_with_dissent_record(client, provider):
    def respond(body):
        if kind_of(body) == "stage2":
            # The first model puts the third's answer first, the second puts it last, the third prefers the second's
            order = {PREFERRED[0]: [2, 1], PREFERRED[1]: [0, 2], PREFERRED[2]: [1, 0]}[body["model"]]
            return ballot(body["messages"][-1]["content"], lambda text: next(i for i, n in enumerate(order) if PREFERRED[n] in text))
        return None
    provider.responder = respond
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    msg = assistant(client, conv)
    assert [r["response"] for r in msg["stage1"]] == [f"answer from {m}" for m in PREFERRED]
    assert len(msg["stage2"]) == 3 and all("FINAL RANKING" in r["ranking"] and r["status"] == "valid" for r in msg["stage2"])
    dissent = msg["metadata"]["dissent"]
    assert dissent["top_choice_split"] is True and dissent["unanimous_top"] is None
    c = next(r for r in dissent["responses"] if r["model"] == PREFERRED[2])
    assert (c["first_place_votes"], c["last_place_votes"], c["eligible_ballots"]) == (1, 1, 2)
    assert msg["metadata"]["label_to_model"][c["label"]] == PREFERRED[2]


def test_dissent_record_reports_unanimity():
    s1 = [{"model": m, "response": "x", "label": f"Response {c}"} for m, c in zip(PREFERRED, "ABC")]
    tiers = {"A": [["Response B"], ["Response C"]], "B": [["Response A"], ["Response C"]], "C": [["Response B"], ["Response A"]]}
    s2 = [{"model": m, "status": "valid", "tiers": tiers[c]} for m, c in zip(PREFERRED, "ABC")]
    record = voting.dissent_record(s1, voting.tally(s1, s2, PREFERRED))
    assert record["unanimous_top"] == "Response B" and not record["top_choice_split"]
    c = next(r for r in record["responses"] if r["label"] == "Response C")
    assert c["last_place_votes"] == 2 and c["average_rank"] == 2.0


# --- Perspectives -----------------------------------------------------------

def assign(client, mapping):
    settings = client.get("/api/settings").json()
    cfg = next(c for c in settings["configs"] if c["id"] == settings["active_config_id"])
    body = {k: cfg[k] for k in ("name", "council_models", "chairman_model", "reasoning")}
    body["perspectives"] = mapping
    return client.put(f"/api/configs/{cfg['id']}", json=body)


def test_default_perspectives_are_seeded(client):
    names = [p["name"] for p in client.get("/api/perspectives").json()]
    assert names == [
        "Corporate strategist", "Financial analyst", "Technical architect", "Legal and regulatory analyst",
        "Customer advocate", "Driver advocate", "Devil's advocate", "Security and abuse auditor",
        "Chief of staff", "Vision and innovation advocate", "Business advocate", "Research analyst",
        "Principal software architect", "Operations specialist", "Security and privacy advisor",
    ]


def test_perspectives_can_be_created_edited_and_deleted(client):
    created = client.post("/api/perspectives", json={"name": "Ops lead", "instructions": "Think about operations."}).json()
    assert created["builtin"] is False
    edited = client.put(f"/api/perspectives/{created['id']}", json={"name": "Operations lead", "instructions": "Ops."}).json()
    assert edited["name"] == "Operations lead"
    assert assign(client, {PREFERRED[1]: created["id"]}).status_code == 200

    r = client.delete(f"/api/perspectives/{created['id']}").json()
    assert r["unassigned_from"] == ["Preferred council"]
    assert all(not c["perspectives"] for c in r["settings"]["configs"])
    assert client.delete(f"/api/perspectives/{created['id']}").status_code == 404

    # Edited / deleted built-ins can be restored
    client.put("/api/perspectives/devils-advocate", json={"name": "Contrarian", "instructions": "x"})
    client.delete("/api/perspectives/driver-advocate")
    restored = {p["id"]: p for p in client.post("/api/perspectives/restore-defaults").json()["perspectives"]}
    assert restored["devils-advocate"]["name"] == "Devil's advocate" and "driver-advocate" in restored


def test_perspective_assignment_is_validated(client):
    assert assign(client, {"x-ai/grok-9": "financial-analyst"}).status_code == 422  # not a member
    assert assign(client, {PREFERRED[0]: "no-such-perspective"}).status_code == 422
    assert assign(client, {PREFERRED[0]: "financial-analyst"}).status_code == 200


def test_perspectives_shape_answers_but_not_evaluations(client, provider):
    assert assign(client, {PREFERRED[1]: "devils-advocate"}).status_code == 200
    structured_chair(provider)
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))

    stage1 = {r["model"]: r for r in by_kind(provider, "stage1")}
    assert "Devil's advocate" in stage1[PREFERRED[1]]["messages"][0]["content"]
    assert "perspective" not in stage1[PREFERRED[0]]["messages"][0]["content"].lower()
    # Evaluators judge neutrally: no system message, no perspective of their own
    for body in by_kind(provider, "stage2"):
        assert [m["role"] for m in body["messages"]] == ["user"]
        text = body["messages"][0]["content"]
        assert "Devil's advocate" not in text  # a role would reveal the author
        assert PREFERRED[1] not in text  # still anonymous

    msg = assistant(client, conv)
    assert msg["stage1"][1]["perspective"]["name"] == "Devil's advocate"
    assert msg["council"]["perspectives"][PREFERRED[1]]["id"] == "devils-advocate"

    # Editing the library later does not rewrite the stored answer
    client.put("/api/perspectives/devils-advocate", json={"name": "Renamed", "instructions": "y"})
    assert assistant(client, conv)["council"]["perspectives"][PREFERRED[1]]["name"] == "Devil's advocate"


def test_perspective_prompts_are_included_in_the_estimate(client):
    conv = new_conversation(client)
    before = estimate(client, conv, "comparison")["estimate"]["items"]
    assign(client, {PREFERRED[0]: "legal-regulatory"})
    after = estimate(client, conv, "comparison")["estimate"]["items"]
    tokens = lambda items, m: next(i["input_tokens"] for i in items if i["model"] == m and i["stage"] == "stage1")
    assert tokens(after, PREFERRED[0]) > tokens(before, PREFERRED[0])
    assert tokens(after, PREFERRED[1]) == tokens(before, PREFERRED[1])


def test_default_mode_preference_persists(client):
    assert client.put("/api/settings/ui", json={"default_mode": "comparison"}).json()["default_mode"] == "comparison"
    assert client.get("/api/settings").json()["ui"]["default_mode"] == "comparison"
    assert client.put("/api/settings/ui", json={"default_mode": "bogus"}).status_code == 422


# --- Extended council rounds ------------------------------------------------

def round_estimate(client, conv, kind="rebuttal"):
    return client.post(f"/api/conversations/{conv}/rounds/estimate", json={"kind": kind})


def run_round(client, conv, kind="rebuttal", approve=None, key=None):
    body = {"kind": kind, "idempotency_key": key or new_key()}
    if approve is not None:
        body["approved_max_usd"] = approve
    return client.post(f"/api/conversations/{conv}/rounds/stream", json=body)


def extended_conversation(client, provider):
    structured_chair(provider)
    conv = new_conversation(client)
    events_of(send(client, conv, "extended"))
    return conv


def test_extended_mode_runs_the_full_council_first(client, provider):
    conv = extended_conversation(client, provider)
    msg = assistant(client, conv)
    assert msg["mode"] == "extended" and msg["stage3"]["missing_sections"] == []
    assert len(by_kind(provider, "stage2")) == 3 and by_kind(provider, "rebuttal") == []
    assert conversation(client, conv)["costs"][0]["kind"] == "extended"


def test_rounds_always_need_their_own_approval(client, provider):
    conv = extended_conversation(client, provider)
    est = round_estimate(client, conv).json()
    assert est["requires_confirmation"] is True  # even far below the $1 threshold
    assert est["estimate"]["total_usd"] < 1
    assert {i["stage"] for i in est["estimate"]["items"]} == {"rebuttal", "round_synthesis"}
    sent = len(provider.requests)

    r = run_round(client, conv)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirmation_required"
    r = run_round(client, conv, approve=est["estimate"]["required_usd"] / 2)
    assert r.status_code == 409
    assert len(provider.requests) == sent  # nothing was sent
    assert len(conversation(client, conv)["costs"]) == 1


def test_rebuttal_round_preserves_originals_and_is_recorded(client, provider):
    conv = extended_conversation(client, provider)
    original = assistant(client, conv)
    est = round_estimate(client, conv).json()["estimate"]

    events = events_of(run_round(client, conv, approve=est["total_usd"]))
    types = [e["type"] for e in events]
    assert types[0] == "round_start" and "round_responses" in types and types[-1] == "complete"

    rebuttals = by_kind(provider, "rebuttal")
    assert sorted(r["model"] for r in rebuttals) == sorted(PREFERRED)
    own = next(r for r in rebuttals if r["model"] == PREFERRED[1])["messages"][-1]["content"]
    mine = next(a["label"] for a in assistant(client, conv)["stage1"] if a["model"] == PREFERRED[1])
    assert f"yours is {mine}" in own and "(YOUR ORIGINAL ANSWER)" in own
    assert PREFERRED[0] not in own  # evaluations stay anonymous to members
    assert len(by_kind(provider, "round_synthesis")) == 1

    msg = assistant(client, conv)
    for key in ("stage1", "stage2", "stage3", "metadata"):
        assert msg[key] == original[key]
    rnd = msg["rounds"][0]
    assert rnd["kind"] == "rebuttal" and rnd["number"] == 1 and len(rnd["responses"]) == 3
    assert rnd["synthesis"]["missing_sections"] == []

    runs = conversation(client, conv)["costs"]
    round_run = next(r for r in runs if r["kind"] == "rebuttal")
    assert round_run["status"] == "completed"
    assert {c["stage"] for c in round_run["calls"]} == {"rebuttal", "round_synthesis"}
    assert round_run["reserved_usd"] <= est["total_usd"] and round_run["totals"]["total"] <= round_run["reserved_usd"]
    first = conversation(client, conv)["costs"][0]
    assert round_run["assignment_id"] == first["assignment_id"]  # a round belongs to the assignment of its question
    stage_totals = {s["stage"] for s in client.get("/api/spending").json()["by_stage"]}
    assert {"rebuttal", "round_synthesis"} <= stage_totals


def test_reconsideration_round_sees_rebuttals_and_reports_position(client, provider):
    conv = extended_conversation(client, provider)
    for kind in ("rebuttal", "reconsideration"):
        est = round_estimate(client, conv, kind).json()["estimate"]
        events_of(run_round(client, conv, kind, approve=est["total_usd"]))
    prompt = by_kind(provider, "reconsideration")[0]["messages"][-1]["content"]
    assert "ROUND 1 (REBUTTAL)" in prompt and "I concede the pricing point" in prompt
    rounds = assistant(client, conv)["rounds"]
    assert [r["kind"] for r in rounds] == ["rebuttal", "reconsideration"]
    assert all(e["position"] == "changed" for e in rounds[1]["responses"])
    chair = by_kind(provider, "round_synthesis")[-1]["messages"][-1]["content"]
    assert "YOUR PREVIOUS SYNTHESIS" in chair and "ROUND 2 (RECONSIDERATION)" in chair


def test_round_estimate_grows_with_earlier_rounds(client, provider):
    conv = extended_conversation(client, provider)
    first = round_estimate(client, conv).json()["estimate"]
    events_of(run_round(client, conv, approve=first["total_usd"]))
    second = round_estimate(client, conv).json()["estimate"]
    assert second["required_usd"] > first["required_usd"]


def test_rounds_are_limited_and_only_for_extended_mode(client, provider):
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    r = round_estimate(client, conv)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "round_unavailable"

    conv = extended_conversation(client, provider)
    for _ in range(council.MAX_ROUNDS):
        est = round_estimate(client, conv).json()["estimate"]
        events_of(run_round(client, conv, approve=est["total_usd"]))
    r = round_estimate(client, conv)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "round_limit"


def test_round_respects_spending_limits(client, provider):
    conv = extended_conversation(client, provider)
    spent = client.get("/api/spending").json()["periods"]["day"]["total"]
    est = round_estimate(client, conv).json()["estimate"]
    set_limits(client, daily_limit_usd=spent + est["required_usd"] / 2)
    assert round_estimate(client, conv).json()["blocked"]["code"] == "daily_limit"
    sent = len(provider.requests)
    r = run_round(client, conv, approve=est["total_usd"])
    assert r.status_code == 402 and r.json()["detail"]["code"] == "daily_limit"
    assert len(provider.requests) == sent


def test_round_duplicate_submission_is_rejected(client, provider):
    conv = extended_conversation(client, provider)
    est = round_estimate(client, conv).json()["estimate"]
    key = new_key()
    events_of(run_round(client, conv, approve=est["total_usd"], key=key))
    sent = len(provider.requests)
    est2 = round_estimate(client, conv).json()["estimate"]
    r = run_round(client, conv, approve=est2["total_usd"], key=key)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    assert len(provider.requests) == sent


def test_round_member_failure_is_reported_not_retried(client, provider):
    conv = extended_conversation(client, provider)
    provider.behaviour[PREFERRED[2]] = "http500"
    est = round_estimate(client, conv).json()["estimate"]
    events_of(run_round(client, conv, approve=est["total_usd"]))
    assert len([r for r in by_kind(provider, "rebuttal") if r["model"] == PREFERRED[2]]) == 1
    rnd = assistant(client, conv)["rounds"][0]
    assert rnd["failed_models"] == [PREFERRED[2]]
    assert len(rnd["responses"]) == 2 and not rnd["synthesis"].get("error")
    run = next(r for r in conversation(client, conv)["costs"] if r["kind"] == "rebuttal")
    failed = next(c for c in run["calls"] if c["model"] == PREFERRED[2] and c["stage"] == "rebuttal")
    assert failed["category"] == "unconfirmed"


def test_round_without_catalog_is_blocked(client, provider):
    from conftest import set_catalog_down
    conv = extended_conversation(client, provider)
    set_catalog_down()
    est = round_estimate(client, conv).json()
    assert est["blocked"]["code"] == "no_cost_bound"
    sent = len(provider.requests)
    r = run_round(client, conv, approve=5)
    assert r.status_code == 503 and len(provider.requests) == sent


def test_round_output_cap_is_sent_and_configurable(client, provider):
    conv = extended_conversation(client, provider)
    set_limits(client, round_max_tokens=1000, flexible_output=False)
    est = round_estimate(client, conv).json()["estimate"]
    events_of(run_round(client, conv, approve=est["total_usd"]))
    assert {r["max_tokens"] for r in by_kind(provider, "rebuttal")} == {1000}
    assert by_kind(provider, "round_synthesis")[0]["max_tokens"] == settings_store.DEFAULT_SPENDING["stage3_max_tokens"]


def test_missing_section_check():
    assert council.missing_sections(FULL_SYNTHESIS) == []
    assert council.missing_sections("") == SECTIONS
    assert council.missing_sections("### executive recommendation:\nx") == SECTIONS[1:]
    assert spending.STAGES.index("rebuttal") < spending.STAGES.index("title")


# ---- Recommending more investigation ------------------------------------------------

MORE = """FURTHER INVESTIGATION
QUESTION: What do airports in Texas charge per pickup, and from when?
VALUE: It settles whether the margin holds; above $6 the recommendation flips.
SOURCES: web
RESOURCES: balanced"""


@pytest.mark.parametrize("text,expected", [
    (f"Wait for the figures.\n\n{MORE}", ("balanced", True, False)),
    (f"Wait.\n\n**{MORE.replace(chr(10), chr(10) + '**', 1)}".replace("QUESTION:", "QUESTION:**").replace("SOURCES: web", "SOURCES: both"), ("balanced", True, True)),
    ("Wait.\n\n## " + MORE.replace("RESOURCES: balanced", "RESOURCES: whatever it takes"), (None, True, False)),
])
def test_recommendation_to_investigate_further_is_read(text, expected):
    found = council.parse_further(text)
    assert (found["resources"], found["web"], found["project"]) == expected
    assert found["question"].startswith("What do airports in Texas charge") and "margin" in found["value"]
    assert text[:found["start"]].strip().startswith("Wait") and "FURTHER" not in text[:found["start"]]


@pytest.mark.parametrize("text", ["Good enough to decide.", "Further investigation is not needed.", "FURTHER INVESTIGATION\nQUESTION: none"])
def test_no_recommendation_is_made_up(text):
    assert council.parse_further(text) is None


def test_further_investigation_is_only_offered_and_belongs_to_the_same_assignment(client, provider):
    provider.responder = lambda body: f"{FULL_SYNTHESIS}\n\n{MORE}" if body["messages"][-1]["content"].startswith("You are the Chairman") else None
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    stage3 = assistant(client, conv)["stage3"]
    assert stage3["further"]["question"].startswith("What do airports") and stage3["missing_sections"] == []
    assert len(conversation(client, conv)["costs"]) == 1  # it runs only if the owner sends it
    first = conversation(client, conv)["costs"][0]["run_id"]
    events_of(client.post(f"/api/conversations/{conv}/message/stream", json={
        "content": stage3["further"]["question"], "mode": "council", "web": True, "resources": stage3["further"]["resources"],
        "continues": first, "idempotency_key": new_key(), "approved_max_usd": 5}))
    assert [r["assignment_id"] for r in conversation(client, conv)["costs"]] == [first, first]


def test_long_silent_steps_keep_the_connection_open(monkeypatch):
    monkeypatch.setattr(main, "KEEP_ALIVE_SECONDS", 0.01)

    async def read():
        queue = asyncio.Queue()
        body = main._sse(queue).body_iterator
        silent = await body.__anext__()
        for event in ({"type": "complete"}, None):
            await queue.put(event)
        return silent, [chunk async for chunk in body]
    silent, rest = asyncio.run(asyncio.wait_for(read(), 5))
    assert silent.startswith(":")  # a comment, which readers of the stream ignore
    assert rest[-1] == 'data: {"type": "complete"}\n\n'
