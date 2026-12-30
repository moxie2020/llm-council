"""Decision quality: what members, evaluators and the chairman are told, and what they must not be told.

Regression tests for an independent review of the deliberation. All models are simulated, so these
tests show what the models are given, not how well they judge.
"""

import json
import re

import pytest

from backend import council, estimates, packets, research, resources, settings_store, spending, storage, voting
from conftest import PREFERRED, ballot, events_of, new_conversation, new_key, set_limits, tool_call
from test_modes import FULL_SYNTHESIS, kind_of, run_round
from test_projects import make_project, project_conversation, upload
from test_research import CHOICE, estimate, event, part_of, parts, roomy, run, system_of, web  # noqa: F401

ASTRA, OPUS, NEON = PREFERRED
Q = "Should we expand to a second city?"


def text_of(body):
    return "\n".join(str(m["content"]) for m in body["messages"])


def stored(client, conv):
    return client.get(f"/api/conversations/{conv}").json()["messages"][-1]


def steps(provider, kind):
    return [r for r in provider.requests if kind_of(r) == kind]


def answering(provider):
    """Everything but the call that names the conversation, which may come at any time."""
    return [r for r in provider.requests if kind_of(r) != "title"]


# --- What the others are told about an answer ---------------------------------------------------------------

def test_nobody_learns_from_any_text_who_wrote_it(client, provider):
    """Models give themselves away in answers, evaluations, syntheses and rounds, and all of these travel."""
    roomy(client)
    say = "As Claude Opus 5.6, I would wait.\n"

    def respond(body):
        text, kind = body["messages"][-1]["content"], kind_of(body)
        if kind == "stage2":
            return say + ballot(text)
        return None if kind == "title" else say + (FULL_SYNTHESIS if kind in ("stage3", "round_synthesis") else "The depot is too small.")
    provider.responder = respond
    pid = make_project(client)
    conv = project_conversation(client, pid)
    run(client, conv, content=Q, mode="extended", challenge=True)
    for kind in ("rebuttal", "cross_examination"):
        events_of(run_round(client, conv, kind, approve=100))
    run(client, conv, content="And what about winter?", mode="single")
    run(client, project_conversation(client, pid), content="How large is the depot, and is it too small?", mode="single")
    assert "The depot is too small." in text_of(answering(provider)[-1])  # found in the project
    for body in answering(provider):
        # Only its author gets an answer back as it was
        others = re.sub(rf"(YOUR OWN PROPOSAL|YOUR ORIGINAL ANSWER)(.*?){re.escape(say.strip())}", r"\1\2", text_of(body), count=1, flags=re.S)
        assert "Claude" not in others and "Opus" not in others, (kind_of(body), others[others.index("Claude") - 300:][:400])
    assert len(steps(provider, "stage2")) == 3 and steps(provider, "round_synthesis")


def test_an_answer_that_was_cut_off_is_not_blamed_on_its_author(client, provider):
    provider.behaviour[OPUS] = "truncated"
    conv = new_conversation(client)
    run(client, conv, content=Q, mode="council")
    note = "[Cut off here by the app's length limit, not by its author.]"
    for r in [*steps(provider, "stage2"), *steps(provider, "stage3")]:
        assert text_of(r).count(note) == (0 if r["model"] == OPUS else 1)  # its author sees its own proposal as it was


def test_self_criticism_reaches_the_chairman_with_the_answer_it_is_about(client, provider):
    provider.responder = lambda b: ballot(b["messages"][-1]["content"], extra=f"\nSELF-REVIEW\nWeak point of {PREFERRED.index(b['model'])}.\n"
                                          ) if kind_of(b) == "stage2" else None
    conv = new_conversation(client)
    run(client, conv, content=Q, mode="council")
    label = {a["model"]: a["label"] for a in stored(client, conv)["stage1"]}
    chair = text_of(steps(provider, "stage3")[0])
    for n, m in enumerate(PREFERRED):
        assert f"- Author of {label[m]}: Weak point of {n}." in chair and chair.count(f"Weak point of {n}.") == 1  # and not among the evaluations


def test_a_chairman_without_a_valid_vote_is_told_not_to_claim_one(client, provider):
    provider.responder = lambda b: "I like all of them." if kind_of(b) == "stage2" and b["model"] != ASTRA else None
    run(client, content=Q, mode="council")
    chair = text_of(steps(provider, "stage3")[0])
    assert "No valid ranking" in chair and "Do not present any proposal as preferred by the council." in chair


def test_a_chairman_with_three_models_is_told_how_thin_the_vote_is(client, provider):
    run(client, content=Q, mode="council")
    assert "- Caution: At least one comparison was decided by a single independent model" in text_of(steps(provider, "stage3")[0])


def test_the_challenger_sees_the_answers_and_not_only_the_synthesis(client, provider):
    roomy(client)
    provider.responder = lambda b: f"Point {PREFERRED.index(b['model'])}." if kind_of(b) == "stage1" and "independent challenger" not in text_of(b) else None
    run(client, content=Q, mode="council", challenge=True)
    [sent] = [text_of(r) for r in provider.requests if "You are an independent challenger" in text_of(r)]
    assert all(f"Point {n}." in sent for n in range(3))


def test_what_follows_a_recommended_investigation_is_part_of_the_answer():
    text = ("## Recommendation\nWait.\n\nFURTHER INVESTIGATION\nQUESTION: What does the lease say about leaving early?\nVALUE: It could change\nthe advice.\n"
            "SOURCES: project material\nRESOURCES: economy\n\n## Risks\nThe lease.")
    found = council.parse_further(text)
    assert found["question"].startswith("What does the lease") and found["value"] == "It could change the advice." and found["project"]
    assert text[:found["start"]].rstrip().endswith("Wait.") and text[found["end"]:].strip() == "## Risks\nThe lease."


def test_roles_chosen_for_a_question_reach_the_members_and_leave_one_without(client, provider):
    roomy(client)
    text = "Should we sign the airport contract, given the regulations and the liability?"
    preview = estimate(client, content=text, mode="auto")["council"]
    assert preview["mode"] == "council" and preview["auto_roles"]
    run(client, content=text, mode="auto", investigation="none", approach="auto", web=False)
    given = {r["model"]: "Your assigned perspective:" in system_of(r) for r in provider.requests if r["messages"][0]["role"] == "system"
             and "one member of an advisory council" in system_of(r)}
    assert len(given) == 3 and sum(given.values()) == 2


@pytest.mark.parametrize("members, warned", [([ASTRA, OPUS, NEON], False), ([ASTRA, OPUS, f"{OPUS}#2"], True)])
def test_the_owner_is_told_when_a_vote_can_only_be_thin(client, members, warned):
    warnings = " ".join(estimate(client, content=Q, mode="council", committee=[{"model": m.split("#")[0]} for m in members])["warnings"])
    assert ("distinct model" in warnings) == warned, warnings


def test_a_challenge_left_out_for_money_is_announced(client):
    roomy(client)
    text = ("Should we acquire our largest competitor for $5 million, given the debt we would need, the pending lawsuit, the risk of losing our licence "
            "and the long-term strategic effect on the whole market?")
    ask = dict(content=text, mode="auto", investigation="none", web=False)
    full = estimate(client, **ask)
    assert "challenge" in {i["stage"] for i in full["estimate"]["items"]}
    set_limits(client, per_request_limit_usd=round(full["estimate"]["required_usd"] - 0.02, 2))
    less = estimate(client, **ask)
    assert "challenge" not in {i["stage"] for i in less["estimate"]["items"]} and any("challenge of the recommendation was left out" in w for w in less["warnings"])


# --- A second opinion -------------------------------------------------------------------------------------------

def asked_before(client, provider):
    """A project in which the question was answered once, by a chairman who said DENVER-IS-BEST."""
    roomy(client)
    provider.responder = lambda b: None if kind_of(b) in ("title", "stage2") else "Move the depot to Denver, because DENVER-IS-BEST."
    pid = make_project(client)
    run(client, project_conversation(client, pid), content="Should we move the depot to Denver?", mode="single")
    provider.requests.clear()
    return pid


def test_asking_again_gives_a_fresh_opinion_and_says_so(client, provider):
    pid = asked_before(client, provider)
    again = estimate(client, project_conversation(client, pid), content="Should we move the depot to Denver now?", mode="single")
    assert any("This was asked before in this project" in w for w in again["warnings"]) and again["context"]["earlier_answers"] >= 1

    def look(body):  # and it can't be found by searching either
        if kind_of(body) == "title":
            return None
        if body.get("tools") and not any(m["role"] == "tool" for m in body["messages"]):
            return {"content": "", "tool_calls": [tool_call("search_project", query="move the depot to Denver")]}
        return "My own view."
    provider.responder = look
    upload(client, pid, "lease.txt", b"The Denver depot lease ends in May.")
    run(client, project_conversation(client, pid), content="Should we move the depot to Denver now?", mode="single", investigation="quick")
    asked = answering(provider)
    assert "The Denver depot lease ends in May." in text_of(asked[-1]) and any(m["role"] == "tool" for m in asked[-1]["messages"])
    assert "DENVER-IS-BEST" not in json.dumps(asked)


def test_a_different_question_still_builds_on_earlier_answers(client, provider):
    pid = asked_before(client, provider)
    e = estimate(client, project_conversation(client, pid), content="Which trucks should serve the Denver depot?", mode="single")
    assert not any("asked before" in w for w in e["warnings"])
    run(client, project_conversation(client, pid), content="Which trucks should serve the Denver depot?", mode="single")
    assert "DENVER-IS-BEST" in system_of(answering(provider)[0])


def test_a_search_leaves_out_this_conversation_and_names_no_model(client, provider):
    pid = asked_before(client, provider)
    conv = project_conversation(client, pid)
    upload(client, pid, "lease.txt", b"The lease ends in May.")
    provider.responder = lambda b: None if kind_of(b) == "title" else "THIS-CONVERSATION is about trucks for the Denver depot."
    run(client, conv, content="Which trucks should serve the Denver depot?", mode="single")
    provider.requests.clear()
    provider.responder = lambda b: None if kind_of(b) == "title" else (
        {"content": "", "tool_calls": [tool_call("search_project", query="Denver depot")]} if b.get("tools") and b["messages"][-1]["role"] != "tool"
        else "Done.")
    run(client, conv, content="And how many drivers are needed there?", mode="single", investigation="quick", include_history=False)
    [found] = [m["content"] for m in answering(provider)[-1]["messages"] if m["role"] == "tool"]
    assert "DENVER-IS-BEST" in found and "THIS-CONVERSATION" not in found
    assert not any(name in found for m in PREFERRED for name in (m, m.split("/")[1]))


def test_a_long_list_of_matches_is_not_presented_as_everything(client, provider):
    roomy(client)
    pid = make_project(client)
    for n in range(30):
        upload(client, pid, f"memo{n}.txt", f"Memo {n}. The depot in Denver needs repair number {n}. ".encode() * 30)
    provider.responder = lambda b: None if kind_of(b) == "title" else (
        {"content": "", "tool_calls": [tool_call("search_project", query="Denver depot repair")]} if b.get("tools") and b["messages"][-1]["role"] != "tool"
        else "Done.")
    run(client, project_conversation(client, pid), content="Which repairs does the Denver depot need?", mode="single", investigation="quick")
    first, second = answering(provider)[:2]
    assert re.search(r"\(At least \d+ further matching excerpt\(s\) did not fit and are not shown", system_of(first))
    assert "There may be more: search in other words" in second["messages"][-1]["content"]


def test_the_best_matches_are_called_that_even_if_they_all_fit(client, provider):
    pid = make_project(client)
    for n in range(20):
        upload(client, pid, f"note{n}.txt", f"The depot in Denver needs repair number {n}.".encode())
    run(client, project_conversation(client, pid), content="Which repairs does the Denver depot need?", mode="single", investigation="none")
    assert "(These are the best matches; the project may hold more.)" in system_of(answering(provider)[0])


# --- Investigating together --------------------------------------------------------------------------------------

def test_what_the_common_researcher_searched_for_and_missed_stays_with_it(web, provider):  # noqa: F811
    """Its search words and gaps would tell the others what it thought important."""
    roomy(web)
    run(web, mode="council", approach="hybrid", investigation="quick")
    others = [r for r in provider.requests if part_of(r) in ("member", "evaluator", "chairman")]
    assert len(others) >= 7 and "- The fee" in CHOICE
    for r in others:
        assert "permits as researcher words it" not in text_of(r) and "Reported gap: The fee" not in text_of(r)


def test_the_findings_of_a_common_researcher_dont_say_who_it_is(web, provider):  # noqa: F811
    roomy(web)
    before = provider.responder

    def signed(body):
        text = before(body)
        return f"As Gemini 4 Neon, I found this.\n{text}" if part_of(body) in ("researcher", "checker") and isinstance(text, str) else text
    provider.responder = signed
    run(web, mode="council", approach="economical", investigation="quick", check=True)
    for r in parts(provider, "member"):
        assert "I found this" in system_of(r) and "The fee is disputed" in system_of(r) and "Gemini" not in system_of(r)


def test_a_council_whose_research_failed_knows_it(web, provider):  # noqa: F811
    roomy(web)
    before = provider.responder
    provider.responder = lambda b: "" if part_of(b) == "researcher" else before(b)
    run(web, mode="council", approach="economical", investigation="quick")
    members = parts(provider, "member")
    assert members and all("RESEARCH FOR THIS QUESTION FAILED" in system_of(r) for r in members)


def test_the_shared_evidence_says_who_saw_what_and_what_is_missing():
    packet = packets.Packet.freeze("r", Q, None, None, None, [])
    packet.add(OPUS, "open_web_page", {}, "lease.example", "The lease ends in May. " * 40, "web", url="https://lease.example/")
    packet.add(NEON, "open_web_page", {}, "lease.example", "The lease ends in May. " * 40, "web", url="https://lease.example/")
    packet.add(NEON, "search_web", {"query": "rent"}, "rent.example", "Rent rises by 4%. " * 200, "web", url="https://rent.example/", excerpt=True)
    packet.member(OPUS)["gaps"] = ["The signed contract"]
    packet.member(packets.RESEARCHER)["gaps"] = ["What the common researcher missed"]
    text = packet.share([{"model": m, "response": "See [E1]."} for m in PREFERRED], 1500)
    assert "lease.example; seen by 2 of 3 members before they answered" in text and "seen by 1 of 3 members" in text
    assert "- [E2] rent.example: included in part" in text.split("NOT SHOWN IN FULL:")[1] and "Reported gap: The signed contract" in text
    assert "What the common researcher missed" not in text
    assert packet.web_coverage() == {"searches": 1, "pages": 2, "pages_opened": 1}  # found is not opened
    assert "1 of 2 pages found were opened" in text


@pytest.mark.parametrize("quote, found", [
    ("Operators need a licence", True), ("operators need ... from the city", True), ("Operators need a licence ... and pay $900", False),
    ("a licence … from the state", False), ("...", False)])
def test_a_quote_with_words_left_out_must_be_there_in_all_its_parts(quote, found):
    page = research._normal("Operators need a licence, which they get from the city.")
    assert research._holds(page, quote) == found


def test_a_shared_first_place_is_not_a_win_in_the_track_record(client, provider, monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DATA_DIR", str(tmp_path))  # only this test's conversation
    provider.responder = lambda b: "FINAL RANKING\n" + "\n".join(f"1. {c}" for c in sorted(set(voting.CODE.findall(text_of(b))))[:1]) + " = " + " = ".join(
        sorted(set(re.findall(r"^=== (P-\d{3})", text_of(b), re.M)))[1:]) if kind_of(b) == "stage2" else None
    conv = new_conversation(client)
    run(client, conv, content=Q, mode="council")
    votes = stored(client, conv)["metadata"]["votes"]
    assert votes["sufficient"] and all(r["tied"] and r["rank"] == 1 for r in votes["ranking"]), votes
    [area] = [a for a in client.get("/api/performance").json()["areas"] if a["area"] == "strategy"]
    assert [m["first_places"] for m in area["models"]] == [0, 0, 0]


# --- Limits while looking things up --------------------------------------------------------------------------------

def restless(tool="search_project", **args):
    """A model that asks for another lookup every time it is allowed to."""
    def respond(body):
        if kind_of(body) == "title":
            return None
        if body.get("tools") and body.get("tool_choice") != "none":
            n = len(body["messages"])
            return {"content": "", "tool_calls": [tool_call(tool, n, query=f"depot {n}", **args)]}
        return "Final answer."
    return respond


def looked_up(client, provider, **more):
    pid = make_project(client)
    upload(client, pid, "depot.txt", b"The depot needs repair.")
    conv = project_conversation(client, pid)
    events = run(client, conv, content="What does the depot need?", mode="single", single_model=OPUS, investigation="quick", **more)
    return stored(client, conv), event(events, "cost")["data"]


def test_looking_things_up_ends_at_the_step_limit(client, provider):
    provider.responder = restless()
    message, cost = looked_up(client, provider)
    [found] = [a["investigation"] for a in ([message["stage3"]] if message["stage3"] else message["stage1"])]
    assert found["steps"] == resources.TIERS["quick"]["steps"] and found["stopped"] == "stopped by the step limit"
    assert sum(1 for r in provider.requests if r.get("tools")) == found["steps"] + 1  # and then it had to answer


def test_the_money_for_the_answer_is_never_used_for_lookups(client, provider):
    """Lookups that cost far more than expected end early, and the answer is still paid for."""
    provider.responder, provider.costs[OPUS] = restless(), 0.09
    set_limits(client, per_request_limit_usd=0.5)
    message, cost = looked_up(client, provider)
    [answer] = [message["stage3"]] if message["stage3"] else message["stage1"]
    assert answer["investigation"]["stopped"] == "stopped by the money set aside for you" and answer["response"] == "Final answer."
    assert 1 <= answer["investigation"]["steps"] < resources.TIERS["quick"]["steps"]
    assert cost["totals"]["total"] <= cost["reserved_usd"] and all(c["status"] == "ok" for c in cost["calls"])


def dear(provider, respond, turns=1.0, as_planned=False):
    """Lookup turns cost this part of their worst case, everything else all of it, or with `as_planned` what is likely."""
    def costly(body):
        if kind_of(body) != "title":
            with spending.connection() as conn:
                usd = conn.execute("SELECT MAX(bound_usd) FROM calls WHERE status = 'pending' AND model = ?", (body["model"],)).fetchone()[0]
            if body.get("tools") and body.get("tool_choice") != "none":
                usd *= turns
            elif as_planned:
                planned = estimates.output_cap(settings_store.get_spending_limits(), kind_of(body), (body.get("reasoning") or {}).get("effort"))
                longer = (body["max_tokens"] - planned) * estimates.price_for(body["model"])["output"] / 1e6
                usd = estimates.LIKELY_SHARE * (usd - longer)
            provider.costs[body["model"]] = usd
        return respond(body)
    provider.responder = costly


@pytest.mark.parametrize("turns", [1.0, 0.6, 0.2])
def test_lookups_leave_later_steps_what_they_count_on(client, provider, turns):
    """With no more money than the plan needs, whatever a turn costs of its worst case."""
    dear(provider, lambda b: restless()(b) if kind_of(b) not in ("stage2", "stage3") else None, turns, as_planned=True)
    set_limits(client, per_request_limit_usd=25, daily_limit_usd=100, monthly_limit_usd=100)
    pid = make_project(client)
    upload(client, pid, "depot.txt", b"The depot needs repair.")
    conv, question = project_conversation(client, pid), {"content": "What does the depot need?", "mode": "council", "investigation": "deep", "approach": "independent",
                                                            "efforts": {m: "high" for m in (*PREFERRED, "chairman")}}
    plan = client.post(f"/api/conversations/{conv}/estimate", json=question).json()["estimate"]
    set_limits(client, per_request_limit_usd=round(plan["required_usd"] + 0.005, 2))
    cost = event(run(client, conv, **question), "cost")["data"]
    assert cost["reserved_usd"] == pytest.approx(plan["required_usd"], abs=0.011) and all(c["status"] == "ok" for c in cost["calls"])
    looked = sum(c["cost_usd"] for c in cost["calls"] if c["stage"] in ("investigate", "stage1"))
    likely = sum(i["likely_usd"] for i in plan["items"] if i["stage"] == "stage1")
    assert looked <= likely + 1e-6 or turns == 1  # one turn may cost its worst case
    assert all(a["investigation"]["steps"] >= 1 for a in stored(client, conv)["stage1"])
    for stage in ("stage2", "stage3"):
        cap = estimates.output_cap(settings_store.get_spending_limits(), stage, "high")
        assert [r["max_tokens"] >= cap for r in steps(provider, stage)] == [True] * (3 if stage == "stage2" else 1), stage


@pytest.mark.parametrize("limit", [0.75, 1, 2, 3])
def test_the_answer_is_paid_for_even_if_every_turn_costs_its_worst_case(client, provider, limit):
    dear(provider, restless())
    set_limits(client, per_request_limit_usd=limit, confirm_threshold_usd=0.2)
    message, cost = looked_up(client, provider, efforts={OPUS: "high"})
    [answer] = [message["stage3"]] if message["stage3"] else message["stage1"]
    assert answer["response"] == "Final answer." and answer["investigation"]["stopped"] == "stopped by the money set aside for you"
    cap = estimates.output_cap(settings_store.get_spending_limits(), "stage1", "high", OPUS)
    assert answering(provider)[-1]["max_tokens"] >= cap  # with its full length
    assert cost["totals"]["total"] <= cost["reserved_usd"] + 1e-6 and all(c["status"] == "ok" for c in cost["calls"])


@pytest.mark.parametrize("cut_off", [None, "The depot needs", ""])
def test_with_little_money_left_a_turn_is_shorter_rather_than_missing(client, provider, cut_off):
    """And if such a turn was too short for what the model did in it, there is still money for a whole answer."""
    cap = estimates.output_cap(settings_store.get_spending_limits(), "investigate", "high", OPUS)
    turns = lambda: [r for r in answering(provider) if r.get("tools") and r.get("tool_choice") != "none"]
    short = lambda body: body["max_tokens"] < cap

    def respond(body):
        if short(body) and body.get("tools") and body.get("tool_choice") != "none" and cut_off is not None:
            return {"content": cut_off, "finish_reason": "length"}
        return restless()(body)
    provider.responder, provider.costs[OPUS] = respond, 0.07
    set_limits(client, per_request_limit_usd=1)
    message, cost = looked_up(client, provider, efforts={OPUS: "high"})
    [answer] = [message["stage3"]] if message["stage3"] else message["stage1"]
    assert answer["response"] == "Final answer." and not answer.get("truncated")
    assert answer["investigation"]["stopped"] == "stopped by the money set aside for you"
    lengths = [short(r) for r in turns()]
    assert lengths == sorted(lengths) and lengths[-1] and not lengths[0]  # only once a whole turn doesn't fit any more
    assert cut_off is None or lengths.count(True) == 1
    assert turns()[-1]["max_tokens"] == cap / 2 and answering(provider)[-1]["max_tokens"] >= cap
    assert cost["totals"]["total"] <= cost["reserved_usd"] and all(c["status"] == "ok" for c in cost["calls"])


def test_an_eager_member_goes_on_with_what_the_others_left(client, provider):
    set_limits(client, per_request_limit_usd=3, daily_limit_usd=100, monthly_limit_usd=100)
    provider.costs.update({m: 0.12 for m in PREFERRED})
    pid = make_project(client)
    upload(client, pid, "depot.txt", b"The depot needs repair.")
    turns = {}
    for eager in (PREFERRED, [OPUS]):
        provider.responder = lambda b: restless()(b) if b["model"] in eager and kind_of(b) not in ("stage2", "stage3") else None
        conv = project_conversation(client, pid)
        run(client, conv, content="What does the depot need?", mode="council", investigation="deep", approach="independent")
        [opus] = [a for a in stored(client, conv)["stage1"] if a["model"] == OPUS]
        turns[len(eager)] = opus["investigation"]["steps"]
    assert turns[1] > turns[3] + 1


def test_web_searches_end_at_their_limit(client, provider):
    roomy(client)
    provider.responder = lambda b: None if kind_of(b) == "title" else {"content": "", "tool_calls": [
        tool_call("search_web", 10 * len(b["messages"]) + n, query=f"depot repair {len(b['messages'])} {n}") for n in range(3)]} if (
        b.get("tools") and b.get("tool_choice") != "none") else "Final answer."
    looked_up(client, provider, web=True)
    assert len(provider.searches()) == resources.TIERS["quick"]["searches"]
    assert "You have used all your web searches" in text_of([r for r in answering(provider) if r["model"] == OPUS][-1])


def test_a_lookup_turn_leaves_the_money_it_is_told_to_leave(client):
    t = spending.RunTracker("r1", 2.0, {})
    with t.pot(OPUS, "stage1") as pot:
        before = pot.remaining
        call = t.begin_call(OPUS, "investigate", [{"role": "user", "content": "x"}], keep_usd=before - 0.3)
        assert call is not None and call.bound <= 0.3 + 1e-9 and pot.remaining >= before - 0.3 - 1e-9
        assert t.begin_call(OPUS, "investigate", [{"role": "user", "content": "x"}], keep_usd=pot.remaining) is None


def test_a_call_without_a_known_outcome_counts_in_full(client):
    t = spending.RunTracker("r1", 1.0, {})
    call = t.begin_call(OPUS, "stage1", [{"role": "user", "content": "x"}])
    assert t.finish_call(call, "unknown") == call.bound and t.remaining == pytest.approx(1.0 - call.bound)
    again = t.begin_call(OPUS, "stage1", [{"role": "user", "content": "x"}])
    assert t.finish_call(again, "rejected") == 0 and t.remaining == pytest.approx(1.0 - call.bound)


def test_a_follow_up_is_confirmed_when_the_whole_assignment_passes_the_threshold(client, provider):
    """The server refuses it, whatever the screen shows, although the follow-up alone would need no approval."""
    provider.costs = {m: 0.12 for m in PREFERRED}
    set_limits(client, flexible_output=False)
    conv = new_conversation(client)
    ask = lambda **more: client.post(f"/api/conversations/{conv}/message/stream", json={  # noqa: E731
        "content": Q, "mode": "council", "idempotency_key": new_key(), **more})
    assert ask(approved_max_usd=100).status_code == 200
    [first] = client.get(f"/api/conversations/{conv}").json()["costs"]
    asked = ask(continues=first["run_id"])
    assert asked.status_code == 409 and asked.json()["detail"]["code"] == "confirmation_required"
    assert asked.json()["detail"]["estimate"]["total_usd"] < 1 and ask().status_code == 200
