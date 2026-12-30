"""Project workspaces: documents, knowledge entries, search, retrieval and exports.

All model calls are mocked (FakeOpenRouter); nothing is sent or spent.
"""

import json

from backend import knowledge, projects
from conftest import events_of, new_key, submit

TRANSCRIPT = (
    "Fleet meeting notes\r\n"
    "\r\n"
    "Alice: We should pilot the night-shift routing in Leeds first.  \r\n"
    "Bob: The depot lease ends in March, so timing matters.\r\n"
    "Alice: Agreed, but the union consultation must happen before any pilot.\r\n"
)

JSON_CHAT = json.dumps({
    "messages": [
        {"speaker": "Carol", "timestamp": "2026-11-02T10:00:00Z", "text": "Driver retention fell to 71 percent."},
        {"speaker": "Dan", "timestamp": "2026-11-02T10:01:00Z", "text": "Exit interviews blame unpredictable rotas."},
    ]
})


def make_project(client, name="Fleet", instructions=""):
    r = client.post("/api/projects", json={"name": name, "instructions": instructions})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def upload(client, pid, filename, data, last_modified=None, note=""):
    form = {"note": note}
    if last_modified:
        form["last_modified"] = last_modified
    return client.post(f"/api/projects/{pid}/documents", files={"file": (filename, data)}, data=form)


def project_conversation(client, pid):
    r = client.post("/api/conversations", json={"project_id": pid})
    assert r.status_code == 200, r.text
    assert r.json()["project_id"] == pid
    return r.json()["id"]


def system_text(body):
    return "\n".join(m["content"] for m in body["messages"] if m["role"] == "system")


# --- Documents: verbatim storage, versions, validation ------------------------------

def test_document_stored_verbatim_with_versions(client):
    pid = make_project(client)
    data = TRANSCRIPT.encode()
    r = upload(client, pid, "notes.txt", data, last_modified="1762000000000", note="from the ops share")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "created" and body["version"] == 1
    doc = body["document"]
    v1 = doc["versions"][0]
    assert v1["source_modified_at"].startswith("2025-11-01")
    assert v1["note"] == "from the ops share" and v1["size"] == len(data)

    # Exact bytes back, CRLF and trailing spaces included
    dl = client.get(f"/api/projects/{pid}/documents/{doc['id']}/download")
    assert dl.content == data
    assert 'filename="notes.txt"' in dl.headers["content-disposition"]
    assert client.get(f"/api/projects/{pid}/documents/{doc['id']}").json()["text"] == TRANSCRIPT

    # Identical re-upload is recognised, not duplicated
    again = upload(client, pid, "notes.txt", data).json()
    assert again["status"] == "unchanged" and len(again["document"]["versions"]) == 1

    # A changed file with the same name becomes v2; v1 is kept unchanged
    changed = data + b"Bob: Leeds it is, pending consultation.\r\n"
    v2 = upload(client, pid, "notes.txt", changed).json()
    assert v2["status"] == "new_version" and v2["version"] == 2
    assert client.get(f"/api/projects/{pid}/documents/{doc['id']}/download?version=1").content == data
    old = client.get(f"/api/projects/{pid}/documents/{doc['id']}/download?version=1")
    assert 'filename="notes.v1.txt"' in old.headers["content-disposition"]
    assert client.get(f"/api/projects/{pid}/documents/{doc['id']}/download").content == changed
    assert len(client.get(f"/api/projects/{pid}/documents").json()) == 1


def test_invalid_uploads_are_refused(client, monkeypatch):
    pid = make_project(client)
    assert upload(client, pid, "deck.pdf", b"plain text").status_code == 422  # the content must match the type
    assert upload(client, pid, "tool.exe", b"MZ").status_code == 422
    assert upload(client, pid, "data.json", b"{not json").status_code == 422
    assert upload(client, pid, "latin.txt", "café".encode("latin-1")).status_code == 422
    assert upload(client, pid, "empty.md", b"").status_code == 422
    monkeypatch.setattr(projects.config, "MAX_DOCUMENT_BYTES", 10)
    assert upload(client, pid, "big.md", b"x" * 11).status_code == 422
    assert client.get(f"/api/projects/{pid}/documents").json() == []
    # Path components in the name are dropped, never followed
    monkeypatch.setattr(projects.config, "MAX_DOCUMENT_BYTES", 1000)
    r = upload(client, pid, "../../etc/evil.md", b"# hi")
    assert r.status_code == 200 and r.json()["document"]["filename"] == "evil.md"


def test_instructions_are_persistent_with_history(client):
    pid = make_project(client, instructions="Answer for a UK logistics firm.")
    client.patch(f"/api/projects/{pid}", json={"instructions": "Answer for a UK logistics firm. Use GBP."})
    client.patch(f"/api/projects/{pid}", json={"description": "Fleet planning"})
    p = client.get(f"/api/projects/{pid}").json()
    assert p["instructions"] == "Answer for a UK logistics firm. Use GBP."
    assert [h["text"] for h in p["instructions_history"]] == [
        "Answer for a UK logistics firm.", "Answer for a UK logistics firm. Use GBP."]
    assert p["description"] == "Fleet planning"


# --- Knowledge entries: no automatic promotion ------------------------------------

def _run_in_project(client, provider, pid, question="Should we pilot night routing?"):
    cid = project_conversation(client, pid)
    events = events_of(submit(client, cid, question))
    assert events[-1]["type"] == "complete", events
    return cid


def test_entry_rules_keep_ai_output_and_owner_decisions_apart(client, provider):
    pid = make_project(client)
    cid = _run_in_project(client, provider, pid)
    # A council run never creates entries by itself
    assert client.get(f"/api/projects/{pid}/entries").json() == []

    conv = client.get(f"/api/conversations/{cid}").json()
    answer = conv["messages"][1]["stage3"]
    quote = answer["response"].split("\n")[0][:20] or answer["response"]
    base = {"conversation_id": cid, "message_index": 1, "part": {"type": "stage3"}, "quote": quote}

    # AI output can never be saved as a decision or rejection
    assert client.post(f"/api/projects/{pid}/entries/from-ai", json={**base, "kind": "decision"}).status_code == 422
    # The quote must be verbatim
    bad = client.post(f"/api/projects/{pid}/entries/from-ai", json={**base, "kind": "recommendation",
                                                                    "quote": "Something the model never said"})
    assert bad.status_code == 422
    rec = client.post(f"/api/projects/{pid}/entries/from-ai", json={**base, "kind": "recommendation"})
    assert rec.status_code == 200, rec.text
    rec = rec.json()
    assert rec["author"] == "ai" and rec["kind"] == "recommendation" and rec["status"] == "open"
    assert rec["source"]["model"] == answer["model"] and rec["source"]["label"] == "Chairman synthesis"

    # AI text is immutable; only the owner's note can be added
    assert client.patch(f"/api/projects/{pid}/entries/{rec['id']}", json={"text": "edited"}).status_code == 422
    assert client.patch(f"/api/projects/{pid}/entries/{rec['id']}", json={"note": "worth testing"}).json()["note"] == "worth testing"

    # Owners cannot write "recommendations"; decisions need explicit confirmation
    assert client.post(f"/api/projects/{pid}/entries", json={"kind": "recommendation", "text": "x"}).status_code == 422
    unconfirmed = client.post(f"/api/projects/{pid}/entries",
                              json={"kind": "decision", "text": "Pilot in Leeds", "based_on": rec["id"]})
    assert unconfirmed.status_code == 422
    decision = client.post(f"/api/projects/{pid}/entries", json={
        "kind": "decision", "text": "Pilot in Leeds after consultation", "based_on": rec["id"], "owner_confirmed": True,
    })
    assert decision.status_code == 200, decision.text
    decision = decision.json()
    assert decision["author"] == "owner" and decision["kind"] == "decision"

    entries = {e["id"]: e for e in client.get(f"/api/projects/{pid}/entries").json()}
    # The recommendation stays a recommendation; the decision is a separate owner record
    assert entries[rec["id"]]["kind"] == "recommendation" and entries[rec["id"]]["author"] == "ai"
    assert entries[rec["id"]]["status"] == "decided"
    assert entries[rec["id"]]["text"] == quote
    # The recommendation can't be deleted out from under the decision
    assert client.delete(f"/api/projects/{pid}/entries/{rec['id']}").status_code == 409

    # Rejected proposals, hypotheses and questions are owner kinds of their own
    for kind in ("rejected", "hypothesis", "question"):
        r = client.post(f"/api/projects/{pid}/entries", json={"kind": kind, "text": f"A {kind}"})
        assert r.status_code == 200 and r.json()["kind"] == kind


def test_ai_quote_must_come_from_a_conversation_in_the_same_project(client, provider):
    a, b = make_project(client, "A"), make_project(client, "B")
    cid = _run_in_project(client, provider, a)
    text = client.get(f"/api/conversations/{cid}").json()["messages"][1]["stage1"][0]
    r = client.post(f"/api/projects/{b}/entries/from-ai", json={
        "kind": "hypothesis", "conversation_id": cid, "message_index": 1,
        "part": {"type": "stage1", "model": text["model"]}, "quote": text["response"],
    })
    assert r.status_code == 422


# --- Search -----------------------------------------------------------------------------

def test_search_finds_documents_with_traceable_references(client):
    pid = make_project(client)
    upload(client, pid, "meeting.txt", TRANSCRIPT.encode())
    upload(client, pid, "chat.json", JSON_CHAT.encode())

    hits = client.get(f"/api/projects/{pid}/search", params={"q": "union consultation"}).json()
    assert hits, "expected a hit"
    top = hits[0]
    assert top["source_type"] == "document" and top["label"] == "ORIGINAL SOURCE"
    assert top["ref"]["speaker"] == "Alice" and top["ref"]["line_start"] == 5
    assert "meeting.txt v1" in top["reference"] and "speaker: Alice" in top["reference"]
    assert "consultation" in top["text"]

    hits = client.get(f"/api/projects/{pid}/search", params={"q": "retention"}).json()
    assert hits[0]["ref"]["speaker"] == "Carol" and hits[0]["ref"]["json_path"] == "$.messages[0]"
    assert hits[0]["ref"]["date"] == "2026-11-02T10:00:00Z"

    # Stemming: "rota" finds "rotas"
    assert client.get(f"/api/projects/{pid}/search", params={"q": "rota"}).json()
    # Filter by source type
    assert client.get(f"/api/projects/{pid}/search", params={"q": "retention", "types": "entry"}).json() == []
    # FTS syntax in a query is treated as plain words
    assert client.get(f"/api/projects/{pid}/search", params={"q": 'lease" OR NEAR(*'}).status_code == 200


def test_index_rebuilds_from_stored_files(client):
    pid = make_project(client)
    upload(client, pid, "meeting.txt", TRANSCRIPT.encode())
    knowledge.reset_for_tests()
    hits = client.get(f"/api/projects/{pid}/search", params={"q": "depot lease"}).json()
    assert hits and hits[0]["ref"]["filename"] == "meeting.txt"


def test_projects_are_isolated(client, provider):
    a, b = make_project(client, "A"), make_project(client, "B")
    upload(client, a, "secret.md", b"# Plan\n\nThe Zanzibar acquisition closes in May.\n")
    assert client.get(f"/api/projects/{b}/search", params={"q": "Zanzibar"}).json() == []
    _run_in_project(client, provider, b, "What do our notes say about Zanzibar?")
    for body in provider.chat_requests():
        assert "Zanzibar acquisition" not in json.dumps(body)


# --- Retrieval in council runs --------------------------------------------------------

def test_project_context_is_sent_labelled_and_recorded(client, provider):
    pid = make_project(client, instructions="Always answer in GBP.")
    upload(client, pid, "meeting.txt", TRANSCRIPT.encode())
    client.post(f"/api/projects/{pid}/entries", json={
        "kind": "decision", "text": "Night routing pilot is approved for Leeds.", "owner_confirmed": True})
    client.post(f"/api/projects/{pid}/entries", json={"kind": "rejected", "text": "Night routing in Bristol."})

    cid = project_conversation(client, pid)
    est = client.post(f"/api/conversations/{cid}/estimate", json={"content": "How should the night routing pilot run?"}).json()
    assert est["context"]["project_name"] == "Fleet" and est["context"]["instructions"] is True
    classes = {s["class"] for s in est["context"]["sources"]}
    assert "OWNER DECISION" in classes and "ORIGINAL SOURCE" in classes
    assert any(c.startswith("REJECTED PROPOSAL") for c in classes)

    # Same question outside any project costs less: the context is in the estimate
    plain = client.post("/api/conversations", json={}).json()["id"]
    est_plain = client.post(f"/api/conversations/{plain}/estimate", json={"content": "How should the night routing pilot run?"}).json()
    assert est["estimate"]["required_usd"] > est_plain["estimate"]["required_usd"]
    title_items = [i for i in est["estimate"]["items"] if i["stage"] == "title"]
    plain_title = [i for i in est_plain["estimate"]["items"] if i["stage"] == "title"]
    assert title_items[0]["input_tokens"] == plain_title[0]["input_tokens"]

    events = events_of(submit(client, cid, "How should the night routing pilot run?"))
    council_event = next(e for e in events if e["type"] == "council")
    assert council_event["context"]["sources"]

    paid = [b for b in provider.chat_requests() if "Title:" not in b["messages"][-1]["content"]]
    assert len(paid) == 7  # 3 answers, 3 evaluations, 1 synthesis
    for body in paid:
        sys_text = system_text(body)
        assert "PROJECT INSTRUCTIONS (written by the owner):\nAlways answer in GBP." in sys_text
        assert "OWNER DECISION" in sys_text and "Night routing pilot is approved for Leeds." in sys_text
        assert "REJECTED PROPOSAL" in sys_text
        assert "Only items labelled OWNER DECISION are decisions" in sys_text
    titles = [b for b in provider.chat_requests() if "Title:" in b["messages"][-1]["content"]]
    assert titles and all("PROJECT" not in json.dumps(b) for b in titles)

    stored = client.get(f"/api/conversations/{cid}").json()["messages"][1]
    assert stored["context"]["sources"] == council_event["context"]["sources"]
    assert stored["context"]["project_id"] == pid


def test_cross_conversation_retrieval_within_a_project(client, provider):
    pid = make_project(client)

    def answers(body):
        prompt = body["messages"][-1]["content"]
        if "FINAL RANKING" in prompt or "Title:" in prompt:
            return None
        return "Hydrogen trucks suit the Felixstowe route only if the depot adds refuelling."
    provider.responder = answers
    first = _run_in_project(client, provider, pid, "What is our stance on hydrogen trucks for the Felixstowe route?")
    provider.requests.clear()
    second = project_conversation(client, pid)
    est = client.post(f"/api/conversations/{second}/estimate", json={"content": "Revisit hydrogen trucks Felixstowe"}).json()
    sources = est["context"]["sources"]
    assert any(s["source_type"] == "conversation" and s["source_id"] == first for s in sources)
    labels = {s["class"] for s in sources}
    assert "EARLIER OWNER QUESTION" in labels and "EARLIER AI OUTPUT (not a decision)" in labels


def test_conversations_outside_projects_get_no_context(client, provider):
    make_project(client, instructions="Project-only instructions")
    cid = client.post("/api/conversations", json={}).json()["id"]
    events_of(submit(client, cid, "Anything"))
    for body in provider.chat_requests():
        assert "PROJECT CONTEXT" not in json.dumps(body)
    assert "context" not in client.get(f"/api/conversations/{cid}").json()["messages"][1]


def test_retrieval_can_be_disabled_but_instructions_still_apply(client, provider):
    pid = make_project(client, instructions="Be brief.")
    upload(client, pid, "meeting.txt", TRANSCRIPT.encode())
    client.patch(f"/api/projects/{pid}", json={"retrieval": {"enabled": False}})
    cid = project_conversation(client, pid)
    est = client.post(f"/api/conversations/{cid}/estimate", json={"content": "union consultation"}).json()
    assert est["context"]["sources"] == [] and est["context"]["instructions"] is True


def test_round_estimate_includes_project_context(client, provider):
    pid = make_project(client, instructions="Use GBP.")
    cid = project_conversation(client, pid)
    r = client.post(f"/api/conversations/{cid}/message/stream", json={
        "content": "Plan?", "idempotency_key": new_key(), "mode": "extended", "approved_max_usd": 100})
    events_of(r)
    est = client.post(f"/api/conversations/{cid}/rounds/estimate", json={"kind": "rebuttal"}).json()
    assert est["context"]["instructions"] is True
    # The current conversation is not retrieved into its own round
    assert all(s["source_id"] != cid for s in est["context"]["sources"])


# --- Conversation organisation and export ---------------------------------------------

def test_conversation_filtering_and_moving(client, provider):
    pid = make_project(client)
    inside = project_conversation(client, pid)
    outside = client.post("/api/conversations", json={}).json()["id"]
    ids = {c["id"] for c in client.get("/api/conversations", params={"project_id": pid}).json()}
    assert ids == {inside}
    assert outside in {c["id"] for c in client.get("/api/conversations", params={"project_id": "none"}).json()}
    assert client.post("/api/conversations", json={"project_id": "11111111-1111-1111-1111-111111111111"}).status_code == 404

    assert client.patch(f"/api/conversations/{outside}", json={"project_id": pid}).json()["project_id"] == pid
    assert len(client.get("/api/conversations", params={"project_id": pid}).json()) == 2
    # A project with conversations can't be deleted
    assert client.delete(f"/api/projects/{pid}").status_code == 409
    for cid in (inside, outside):
        client.patch(f"/api/conversations/{cid}", json={"project_id": None})
    assert client.delete(f"/api/projects/{pid}").status_code == 200


def test_conversation_export_is_verbatim(client, provider):
    pid = make_project(client)
    cid = _run_in_project(client, provider, pid, "Should we lease or buy?")
    conv = client.get(f"/api/conversations/{cid}").json()
    md = client.get(f"/api/conversations/{cid}/export", params={"format": "markdown"})
    assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
    text = md.text
    assert "Should we lease or buy?" in text
    assert "not owner decisions" in text
    for r in conv["messages"][1]["stage1"]:
        assert r["response"] in text
    for r in conv["messages"][1]["stage2"]:
        assert r["ranking"] in text
    assert conv["messages"][1]["stage3"]["response"] in text

    data = client.get(f"/api/conversations/{cid}/export", params={"format": "json"}).json()
    assert data["type"] == "conversation" and data["conversation"]["messages"] == conv["messages"]
    assert data["costs"]


def test_project_export_bundles_originals_and_register(client, provider):
    pid = make_project(client, instructions="Use GBP.")
    upload(client, pid, "meeting.txt", TRANSCRIPT.encode())
    upload(client, pid, "meeting.txt", (TRANSCRIPT + "Bob: v2\r\n").encode())
    upload(client, pid, "tricky.md", b"```\ncode\n```\n")
    client.post(f"/api/projects/{pid}/entries", json={"kind": "question", "text": "Who funds the pilot?"})
    _run_in_project(client, provider, pid)

    bundle = client.get(f"/api/projects/{pid}/export", params={"format": "json"}).json()
    assert bundle["type"] == "project" and bundle["project"]["instructions"] == "Use GBP."
    doc = next(d for d in bundle["documents"] if d["filename"] == "meeting.txt")
    assert [v["text"] for v in doc["versions"]] == [TRANSCRIPT, TRANSCRIPT + "Bob: v2\r\n"]
    assert bundle["entries"][0]["text"] == "Who funds the pilot?"
    assert len(bundle["conversations"]) == 1 and bundle["conversations"][0]["costs"]

    md = client.get(f"/api/projects/{pid}/export", params={"format": "markdown"}).text
    assert "## Original documents" in md and "Who funds the pilot?" in md
    # A document containing ``` is fenced with a longer fence, so its text survives intact
    assert "````text\n```\ncode\n```\n\n````" in md


def test_projects_require_login(provider):
    from fastapi.testclient import TestClient
    from backend import main
    anon = TestClient(main.app)
    assert anon.get("/api/projects").status_code == 401
    assert anon.post("/api/projects", json={"name": "x"}).status_code == 401
