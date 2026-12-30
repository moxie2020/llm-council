"""Blind ballots: codes, order, eligibility, validation, counting and concealment. No model is called."""

import random
import re

import pytest

from backend import council, performance, voting
from conftest import PREFERRED, ballot, events_of, new_conversation, new_key

A, B, C = PREFERRED


def answers(*models, **extra):
    results = [{"model": m, "response": f"proposal {i}", **extra} for i, m in enumerate(models)]
    voting.label_responses(results)
    return results


def evaluate(results, evaluators, choose):
    """Evaluations as read from well-formed ballots; choose(evaluator, member) -> sort key."""
    papers, author = voting.ballot_papers(evaluators, results), {r["label"]: r["model"] for r in results}
    out = []
    for e in evaluators:
        order = sorted(papers[e]["codes"].items(), key=lambda kv: choose(e, author[kv[1]]))
        text = "FINAL RANKING\n" + "\n".join(f"{i}. {c}" for i, (c, _) in enumerate(order, 1))
        out.append({"model": e, "codes": papers[e]["codes"], "ranking": text, **voting.read_ballot(text, papers[e])})
    return out


PAPER = {"codes": {"P-101": "Response B", "P-202": "Response A", "P-303": "Response C"}, "counted": True}


# --- Ballot papers ---

def test_every_evaluator_gets_its_own_codes_and_order_without_its_own_model():
    results = answers(A, B, f"{B}#2", C)
    papers = voting.ballot_papers([A, B, f"{B}#2", C], results)
    author = {r["label"]: r["model"] for r in results}
    codes = [c for p in papers.values() for c in p["codes"]]
    assert len(codes) == len(set(codes))
    assert sorted(author[x] for x in papers[B]["codes"].values()) == sorted([A, C])
    assert sorted(author[x] for x in papers[f"{B}#2"]["codes"].values()) == sorted([A, C])
    assert len(papers[A]["codes"]) == 3


def test_labels_and_positions_are_evenly_spread():
    """No member is favoured by a letter or a place on the ballot."""
    voting.rng = random.Random(7)
    try:
        first, letter_a = {A: 0, B: 0}, {A: 0, B: 0, C: 0}
        for _ in range(3000):
            results = answers(A, B, C)
            author = {r["label"]: r["model"] for r in results}
            letter_a[author["Response A"]] += 1
            first[author[next(iter(voting.ballot_papers([C], results)[C]["codes"].values()))]] += 1
    finally:
        voting.rng = random.SystemRandom()
    assert all(abs(n - 1000) < 120 for n in letter_a.values())
    assert all(abs(n - 1500) < 140 for n in first.values())


# --- Reading ballots ---

@pytest.mark.parametrize("text, status, problem", [
    ("FINAL RANKING\n1. P-202\n2. P-101\n3. P-303", "valid", None),
    ("**FINAL RANKING:**\n1) **P-202** = P-101\n2) P-303", "valid", None),
    ("FINAL RANKING\n1. P-202\n2. P-202\n3. P-303", "invalid", "more than once"),
    ("FINAL RANKING\n1. P-999\n2. P-101\n3. P-303", "invalid", "wasn't on its ballot"),
    ("FINAL RANKING\n1. P-202\n2. P-101", "incomplete", "Leaves out Response C"),
    ("FINAL RANKING\nABSTAIN: I can't judge law.", "abstained", "can't judge law"),
    ("I like the second one.", "malformed", "No “FINAL RANKING”"),
    ("FINAL RANKING\nthe first is best", "malformed", "no readable lines"),
    # Ordinary ways to write a ranking
    ("## FINAL RANKING (best first)\n1. P-202: the only one with numbers\n2. P-101, close behind\n3. P-303 (risky)", "valid", None),
    ("FINAL RANKING\n3. P-303\n2. P-101\n1. P-202", "valid", None),
    ("FINAL RANKING\n- P-202\n- P-101\n- P-303", "valid", None),
    ("FINAL RANKING\nP-202 > P-101 > P-303", "valid", None),
    ("FINAL RANKING\n1. P-202\n1. P-101\n1. P-303", "invalid", "the same number"),
])
def test_ballots_are_checked_by_rules(text, status, problem):
    read = voting.read_ballot(text, PAPER)
    assert read["status"] == status
    assert problem is None or problem in read["problems"][0]
    if status == "valid":
        assert read["tiers"][0][0] == "Response A" and read["tiers"][-1] == ["Response C"]


@pytest.mark.parametrize("ranking", ["1. P-202\n1. P-101\n3. P-303", "1. P-202 tied with P-101\n2. P-303", "P-101 = P-202 > P-303"])
def test_a_tie_is_a_tie_however_it_is_written(ranking):
    assert [set(t) for t in voting.read_ballot(f"FINAL RANKING\n{ranking}", PAPER)["tiers"]] == [{"Response A", "Response B"}, {"Response C"}]


def test_a_cut_off_ballot_is_incomplete_and_ties_are_kept():
    assert voting.read_ballot("Long review", PAPER, truncated=True)["status"] == "incomplete"
    tied = voting.read_ballot("FINAL RANKING\n1. P-202 = P-101\n2. P-303", PAPER)
    assert tied["tiers"] == [["Response A", "Response B"], ["Response C"]]


def test_scores_and_components_are_read():
    read = voting.read_ballot(
        "SCORES\nP-101 | evidence quality 4 | feasibility 2\n\nCOMPONENTS\nP-303 | night depot | 5 | combine with P-101 | cheap\n"
        "P-202 | big bang launch | 2 | conflicts with P-303 | risky\n\nFINAL RANKING\n1. P-101\n2. P-202\n3. P-303", PAPER)
    assert read["scores"] == {"Response B": {"evidence quality": 4, "feasibility": 2}}
    assert [(c["label"], c["use"], c["with"], c["rating"]) for c in read["components"]] == [
        ("Response C", "combine", ["Response B"], 5), ("Response A", "conflict", ["Response C"], 2)]


# --- Counting ---

def test_three_models_give_a_ranking_and_self_votes_are_impossible():
    results = answers(A, B, C)
    votes = voting.tally(results, evaluate(results, [A, B, C], lambda e, m: {B: 0, A: 1, C: 2}[m]), [A, B, C])
    assert votes["sufficient"] and [r["model"] for r in votes["ranking"]] == [B, A, C]
    label = {r["model"]: r["label"] for r in results}
    for b in votes["ballots"]:
        assert b["excluded"] == [label[b["model"]]] and label[b["model"]] not in {x for t in b["tiers"] for x in t}
    # Even a stored ballot that names its own proposal is not counted
    forged = [{"model": m, "status": "valid", "tiers": [[label[m]], [label[o] for o in (A, B, C) if o != m]]} for m in (A, B, C)]
    assert not voting.tally(results, forged, [A, B, C])["sufficient"]


def test_many_seats_of_one_model_have_one_vote():
    seats = [A, *(f"{A}#{n}" for n in range(2, 7)), B, C]
    results = answers(A, B, C)
    # Six seats of A prefer B; B prefers C, C prefers A
    votes = voting.tally(results, evaluate(results, seats, lambda e, m: 0 if (e[:6], m) in {(A[:6], B), (B[:6], C), (C[:6], A)} else 1), seats)
    assert {r["score"] for r in votes["ranking"]} == {0.5} and all(r["tied"] and r["rank"] == 1 for r in votes["ranking"])
    assert sum(b["weight"] for b in votes["ballots"] if b["model"].startswith(A)) == pytest.approx(1, abs=0.001)


def test_several_proposals_by_one_model_count_as_one_opponent():
    results = answers(A, B, f"{B}#2", f"{B}#3", C)
    # A and C both rank B's three seats last: beating three seats is worth the same as beating one
    ev = evaluate(results, [A, B, C], lambda e, m: 1 if m.startswith(B) else 0)
    votes = voting.tally(results, ev, [A, B, C])
    top = {r["model"]: r["score"] for r in votes["ranking"]}
    assert votes["sufficient"] and top[A] + top[C] == pytest.approx(1.5)  # (1 against B + their duel) / 2 each


def test_a_ballot_with_a_tie_favours_nobody():
    results = answers(A, B, C)
    label = {r["model"]: r["label"] for r in results}
    tied = [{"model": m, "status": "valid", "tiers": [[label[o] for o in (A, B, C) if o != m]]} for m in (A, B, C)]
    votes = voting.tally(results, tied, [A, B, C])
    assert [r["score"] for r in votes["ranking"]] == [0.5] * 3 and all(r["tied"] for r in votes["ranking"])
    # Nobody is the least favoured then, and two that share the last place are both named
    assert council.minority_label(results, {"aggregate_rankings": votes["ranking"]}) == "the answer furthest from the majority view"
    last = sorted((label[B], label[C]))
    assert council.minority_label(results, {"aggregate_rankings": [
        {"model": A, "rank": 1}, {"model": B, "rank": 2}, {"model": C, "rank": 2}]}) == " or ".join(last)


def test_answers_of_one_model_dont_compete_with_each_other():
    """How a model's two seats compare says nothing about how good they are next to the others."""
    results = answers(A, B, f"{B}#2", C)
    prefer = {A: 0, f"{B}#2": 1, B: 2, C: 3}
    votes = voting.tally(results, evaluate(results, [A, B, C], lambda e, m: prefer[m]), [A, B, C])
    score = {r["model"]: r["score"] for r in votes["ranking"]}
    assert votes["sufficient"] and score[B] == score[f"{B}#2"] == 0.5  # both lose to A and win against C


def test_a_models_seats_share_one_opinion_on_the_criteria():
    results = answers(A, B, C)
    label = next(r["label"] for r in results if r["model"] == C)
    ev = [{"model": m, "status": "abstained", "scores": {label: {"feasibility": given}}} for m, given in ((A, 5), (B, 1), (f"{B}#2", 1), (f"{B}#3", 1))]
    assert voting.tally(results, ev, [A, B, f"{B}#2", f"{B}#3"])["criteria"][label]["feasibility"] == 3


@pytest.mark.parametrize("members, fail, words", [
    ([A, B], [], "Response"), ([A, f"{A}#2", f"{A}#3"], [], "0 independent"), ([A, B, C], [B, C], "Only 1 independent"), ([A], [], "only one proposal"),
])
def test_too_few_independent_voters_give_no_ranking(members, fail, words):
    results = answers(*members)
    ev = [e for e in evaluate(results, members, lambda e, m: m) if e["model"] not in fail] if len(members) > 1 else []
    votes = voting.tally(results, ev, members)
    assert not votes["sufficient"] and votes["ranking"] == [] and words in votes["reason"]
    assert voting.dissent_record(results, votes)["unanimous_top"] is None
    assert [b["status"] for b in votes["ballots"] if b["model"] in fail] == ["failed"] * len(fail)


# --- Concealment ---

@pytest.mark.parametrize("text, gone", [
    ("I am Claude Opus 5.6, made by Anthropic. Expand.", ["Claude", "Anthropic"]),
    ("As an AI model by OpenAI, I would wait.", ["OpenAI"]),
    ("I was trained by Google DeepMind. Expand.", ["Google"]),
    ("Speaking as the Devil's advocate, this fails.", ["Devil"]),
])
def test_statements_of_authorship_are_withheld(text, gone):
    shown = voting.conceal({"response": text, "perspective": {"name": "Devil's advocate"}})
    assert all(g not in shown for g in gone) and "withheld" in shown


@pytest.mark.parametrize("text", [
    "As Claude, I think we should wait.", "This is Claude. I advise waiting.", "Claude here: wait.", "I, Claude, advise waiting.",
    "Speaking as Anthropic's Claude, I advise waiting.", "As an Anthropic model, I can't verify this.", "My training by OpenAI ended in 2026.",
    "I'm Qwen, created by Alibaba Cloud.", "I am Kimi, an assistant by Moonshot AI.", "I'm Command A from Cohere.", "As GPT-6.3 Astra, I would wait.",
    "I am a large language model, trained by Google.", "As a model from Google, my view is wait.", "Wait.\n\n— Claude",
    "In my previous answer as ChatGPT I said wait.", "Note: I was developed by Anthropic.", "My knowledge as Claude ends in October 2026.",
    "As Grok, my answer is no.", "Assistant: Gemini 4 Neon\nWait.", "## Claude's answer\nWait."])
def test_ordinary_ways_to_give_oneself_away_are_withheld(text):
    shown = voting.conceal({"response": text})
    names = "claude|anthropic|openai|gpt|gemini|google|grok|qwen|alibaba|kimi|moonshot|command a|cohere"
    assert not re.search(names, shown, re.I) and "withheld" in shown


def test_a_model_nobody_has_heard_of_is_withheld_by_its_own_name():
    text = "As Zephyr 9, I would wait. Zephyr is also a kind of wind."
    assert voting.conceal({"response": text, "model": "newlab/zephyr-9"}) == "As [identity withheld], I would wait. Zephyr is also a kind of wind."
    assert voting.conceal({"response": text}) == text


def test_subject_matter_about_ai_companies_is_kept():
    text = "OpenAI and Anthropic both sell to fleets. Claude is popular. I am sure Google will enter the market."
    assert voting.conceal({"response": text}) == text


def test_prompt_shows_no_role_author_or_exclusion_and_separates_self_review():
    results = answers(A, B, C)
    for r in results:
        r["perspective"] = {"name": "Financial analyst"}
    paper = voting.ballot_papers([A], results)[A]
    prompt = council.build_ranking_prompt("Expand?", results, A, paper)
    assert "Financial analyst" not in prompt and "Response A" not in prompt and not any(m in prompt for m in PREFERRED)
    own = next(r["response"] for r in results if r["model"] == A)
    assert prompt.count(own) == 1 and prompt.index(own) > prompt.index("YOUR OWN PROPOSAL")


def test_run_reports_failed_and_unreadable_ballots_and_keeps_self_review_out_of_the_vote(client, provider):
    def respond(body):
        text = body["messages"][-1]["content"]
        if text.startswith("You are an independent reviewer"):
            if body["model"] == C:
                return "I like all of them."
            return ballot(text, extra="\nSELF-REVIEW\nMy own cost figure is weak.\n")
        return None
    provider.responder = respond
    conv = new_conversation(client)
    events_of(client.post(f"/api/conversations/{conv}/message/stream", json={"content": "Expand?", "mode": "council", "idempotency_key": new_key()}))
    msg = client.get(f"/api/conversations/{conv}").json()["messages"][-1]
    votes = msg["metadata"]["votes"]
    assert not votes["sufficient"] and msg["metadata"]["aggregate_rankings"] == []
    assert {b["model"]: b["status"] for b in votes["ballots"]} == {A: "valid", B: "valid", C: "malformed"}
    chair = next(r["messages"][-1]["content"] for r in provider.requests if r["messages"][-1]["content"].startswith("You are the Chairman"))
    assert "My own cost figure is weak" in chair.split("AUTHORS' CRITICISM OF THEIR OWN PROPOSALS")[1]
    assert not voting.CODE.search(chair.split("PEER")[-1]) and votes["reason"] in chair


@pytest.mark.parametrize("text", [
    "Should you build on Claude or GPT? Claude Opus costs less per token; I am comparing Gemini with both.",
    "Hire someone as a devil's advocate for each launch. As Google, the company, expands, margins shrink.",
    "The model made by OpenAI is cheaper. I would use Gemini for the long documents.",
    "I have looked at how Anthropic prices its API, and I think it is fair.",
])
def test_advice_about_products_and_roles_stays_readable(text):
    assert voting.conceal({"response": text, "perspective": {"name": "Devil's advocate"}}) == text


def test_an_order_decided_by_single_judges_is_not_presented_as_a_consensus():
    results = answers(A, B, C)
    three = voting.tally(results, evaluate(results, [A, B, C], lambda e, m: m), [A, B, C])
    assert three["sufficient"] and three["judges_per_pair"] == 1 and "not a consensus" in three["caution"]
    four = [A, B, C, "x-ai/grok-9"]
    results = answers(*four)
    more = voting.tally(results, evaluate(results, four, lambda e, m: m), four)
    assert more["sufficient"] and more["judges_per_pair"] == 2 and more["caution"] is None


def test_judging_habits_are_measured_from_stored_ballots(monkeypatch):
    def vote(first, second, winner, status="valid"):
        """A ballot that showed `first` before `second`."""
        loser = second if winner == first else first
        return {"status": status, "codes": {"P-1": first, "P-2": second}, "tiers": [[winner], [loser]]}
    long_short = [{"label": "X", "response": "x" * 500}, {"label": "Y", "response": "y" * 100}]
    alike = [{"label": "X", "response": "x" * 105}, {"label": "Y", "response": "y" * 100}]
    counts = {"order": [0, 0], "length": [0, 0]}
    performance._count_habits({"stage1": long_short, "stage2": [vote("X", "Y", "X"), vote("Y", "X", "X"), vote("Y", "X", "Y"),
                                                                vote("X", "Y", "X", status="invalid")]}, counts)
    performance._count_habits({"stage1": alike, "stage2": [vote("X", "Y", "X")]}, counts)
    performance._count_habits({"stage1": alike, "stage2": [{**vote("X", "Y", "X"), "tiers": [["X", "Y"]]}]}, counts)  # a tie says nothing
    assert counts == {"order": [3, 4], "length": [2, 3]}
    assert "Too few" in performance._habits(counts)["note"]
    assert "influenced by the order" in performance._habits({"order": [70, 100], "length": [50, 100]})["note"]
    assert "longer answers" in performance._habits({"order": [50, 100], "length": [80, 100]})["note"]
    assert "Neither" in performance._habits({"order": [52, 100], "length": [55, 100]})["note"]
