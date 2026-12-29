"""Model identities are withheld from every deliberation prompt (owner decision, Part 6).

Peer evaluators, the chairman (stage 3 and round syntheses) and round
members never see which model wrote an answer or an evaluation, even when the
chairman is itself a member. Identities stay stored for the owner to inspect
after deliberation. All calls are mocked; nothing is sent or spent.
"""

import pytest

from backend import council, knowledge, voting
from conftest import PREFERRED, events_of, new_conversation
from test_modes import assistant, by_kind, extended_conversation, run_round, send, structured_chair
from test_projects import make_project, project_conversation

# Full IDs, the names after the slash and the providers: none may appear
IDENTIFIERS = sorted({m for m in PREFERRED} | {m.split("/")[1] for m in PREFERRED} | {m.split("/")[0] for m in PREFERRED})


def prompt_text(body):
    return "\n".join(m["content"] for m in body["messages"])


def assert_anonymous(bodies, what):
    assert bodies, f"no {what} requests were sent"
    for body in bodies:
        text = prompt_text(body).lower()
        for ident in IDENTIFIERS:
            assert ident.lower() not in text, f"{what} prompt to {body['model']} reveals {ident!r}"


def test_chairman_is_a_member_and_still_sees_no_identities(client, provider):
    structured_chair(provider)
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    chair_requests = by_kind(provider, "stage3")
    assert [r["model"] for r in chair_requests] == [PREFERRED[0]]  # the chairman is also a member
    assert_anonymous(chair_requests, "chairman")
    assert_anonymous(by_kind(provider, "stage2"), "peer evaluation")
    text = prompt_text(chair_requests[0])
    assert "Response A" in text and "Evaluation 1:" in text and "Evaluation by" not in text
    assert "you may be one of the members" in text


def test_extended_rounds_are_anonymous_for_members_and_chairman(client, provider):
    conv = extended_conversation(client, provider)
    events_of(run_round(client, conv, "rebuttal", approve=100))
    events_of(run_round(client, conv, "reconsideration", approve=100))
    assert_anonymous(by_kind(provider, "rebuttal"), "rebuttal")
    assert_anonymous(by_kind(provider, "reconsideration"), "reconsideration")
    syntheses = by_kind(provider, "round_synthesis")
    assert len(syntheses) == 2
    assert_anonymous(syntheses, "round synthesis")
    assert "Author of Response A" in prompt_text(syntheses[-1])


def test_identities_are_kept_for_the_owner_after_deliberation(client, provider):
    structured_chair(provider)
    conv = new_conversation(client)
    events_of(send(client, conv, "council"))
    msg = assistant(client, conv)
    assert [r["model"] for r in msg["stage1"]] == PREFERRED
    assert {r["model"] for r in msg["stage2"]} == set(PREFERRED)
    assert msg["stage3"]["model"] == PREFERRED[0]
    # Labels are random, so only the mapping can tell the owner who wrote what
    assert sorted(msg["metadata"]["label_to_model"]) == ["Response A", "Response B", "Response C"]
    assert msg["metadata"]["label_to_model"] == {r["label"]: r["model"] for r in msg["stage1"]}
    assert {d["model"] for d in msg["metadata"]["dissent"]["responses"]} == set(PREFERRED)


def test_prompt_builders_never_include_model_names():
    stage1 = [{"model": m, "response": f"Answer {i}"} for i, m in enumerate(PREFERRED)]
    stage2 = [{"model": m, "ranking": "FINAL RANKING:\n1. Response A"} for m in PREFERRED]
    rounds = [{"kind": "rebuttal", "responses": [{"model": PREFERRED[1], "response": "Rebuttal"},
                                                   {"model": "unknown/model-x", "response": "Stray"}]}]
    prompts = [
        council.build_ranking_prompt("Q?", stage1, PREFERRED[0], voting.ballot_papers(PREFERRED, stage1)[PREFERRED[0]]),
        council.build_chairman_prompt("Q?", stage1, stage2),
        council.build_chairman_prompt("Q?", stage1, stage2, rounds, "Earlier synthesis"),
        council.build_round_prompt("reconsideration", "Q?", PREFERRED[2], stage1, stage2, rounds),
    ]
    for text in prompts:
        for ident in IDENTIFIERS + ["unknown/model-x", "model-x"]:
            assert ident not in text
    assert "Author of an unlabelled response" in prompts[2]


def test_members_are_told_not_to_reveal_their_identity():
    assert "Do not say which AI model" in council.MEMBER_RULES
    for perspective in (None, {"name": "Critic", "instructions": "Be critical."}):
        assert council.MEMBER_RULES in council.stage1_messages("Q?", perspective)[0]["content"]


def test_earlier_ai_output_in_project_context_is_anonymous(client, provider):
    structured_chair(provider)
    base = provider.responder

    def respond(body):  # earlier answers that share words with the later question
        reply = base(body)
        return "The depot pilot should start in spring, after the union consultation." if reply == "An independent answer." else reply
    provider.responder = respond
    pid = make_project(client, name="Anonymity")
    first = project_conversation(client, pid)
    events_of(send(client, first, "council", content="Should the depot pilot start in spring?"))
    provider.requests.clear()
    second = project_conversation(client, pid)
    events_of(send(client, second, "council", content="Depot pilot spring timing: what did the council say?"))
    sent = [r for r in provider.requests if "PROJECT MATERIAL" in prompt_text(r)]
    assert sent, "earlier answers should be retrieved into the new run"
    assert_anonymous(sent, "project context")
    assert any("by a council member" in prompt_text(r) or "by the chairman" in prompt_text(r) for r in sent)
    # The owner's view of the same sources still names the models
    sources = assistant(client, second)["context"]["sources"]
    assert any(any(m in s["reference"] for m in PREFERRED) for s in sources if s["source_type"] == "conversation")


@pytest.mark.parametrize("anonymous", [True, False])
def test_saved_ai_entry_reference(anonymous):
    result = {"source_type": "entry", "ref": {
        "author": "ai", "created_at": "2026-12-01T00:00:00+00:00", "kind": "recommendation", "status": "open",
        "source": {"label": "Chairman synthesis", "model": PREFERRED[0], "conversation_title": "Depot"}}}
    text = knowledge.reference(result, anonymous=anonymous)
    assert ("Chairman synthesis" in text) and ((PREFERRED[0] in text) is not anonymous)
