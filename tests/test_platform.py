"""Knowledge platform: hybrid search, collections, links, register, brief, budgets."""

import io

import pytest

from backend import knowledge, projects, semantic
from conftest import PREFERRED, events_of, new_key

ASTRA, OPUS, NEON = PREFERRED


@pytest.fixture
def pid(client):
    return client.post("/api/projects", json={"name": "Alpha"}).json()["id"]


def upload(client, pid, name, text):
    r = client.post(f"/api/projects/{pid}/documents", files={"file": (name, io.BytesIO(text.encode()), "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()["document"]["id"]


def entry(client, pid, kind="decision", text="We launch in May.", ok=200, **more):
    body = {"kind": kind, "text": text, **({"owner_confirmed": True} if kind == "decision" else {}), **more}
    r = client.post(f"/api/projects/{pid}/entries", json=body)
    assert r.status_code == ok, r.text
    return r.json()


def answering(provider):
    """System message of the (last) call that answered a question, not the title call."""
    return [r["messages"][0]["content"] for r in provider.requests if "Title:" not in r["messages"][-1]["content"]][-1]


def ask(client, conv, question, **body):
    return client.post(f"/api/conversations/{conv}/message/stream", json={
        "content": question, "idempotency_key": new_key(), "mode": "single", "approved_max_usd": 10, **body})


# --- Retrieval ---

def test_search_finds_paraphrases_that_share_no_words(client, pid):
    if not semantic.available():
        pytest.skip("local embeddings not installed")
    upload(client, pid, "pay.txt", "Chauffeur compensation is thirty dollars hourly.")
    upload(client, pid, "paint.txt", "The office walls are blue and the carpet is grey.")
    hits = client.get(f"/api/projects/{pid}/search", params={"q": "how much do drivers get paid"}).json()
    assert hits[0]["title"] == "pay.txt" and hits[0]["matched"] == ["meaning"]


def test_keyword_search_still_works_without_embeddings(client, pid, monkeypatch):
    monkeypatch.setattr(semantic, "_load", lambda: None)
    upload(client, pid, "a.txt", "The depot lease ends in June.")
    hits = client.get(f"/api/projects/{pid}/search", params={"q": "depot lease"}).json()
    assert hits[0]["matched"] == ["keywords"]
    assert client.get(f"/api/projects/{pid}/conflicts").json()["available"] is False


def test_removed_material_leaves_no_vectors(client, pid):
    doc = upload(client, pid, "a.txt", "The depot lease ends in June.")
    client.delete(f"/api/projects/{pid}/documents/{doc}")
    conn = knowledge._connect()
    assert conn.execute("SELECT count(*) FROM vectors WHERE project_id = ?", (pid,)).fetchone()[0] == 0
    conn.close()


def test_collections_narrow_search_without_touching_documents(client, pid):
    a = upload(client, pid, "a.txt", "Insurance costs rise yearly.")
    upload(client, pid, "b.txt", "Insurance costs fell last quarter.")
    before = projects.read_version(pid, a, 1)
    client.patch(f"/api/projects/{pid}/documents/{a}", json={"collection": "Regulatory"})
    hits = client.get(f"/api/projects/{pid}/search", params={"q": "insurance costs", "collection": "Regulatory"}).json()
    assert {h["title"] for h in hits} == {"a.txt"} and projects.read_version(pid, a, 1) == before


def test_other_projects_are_read_only_when_linked_one_way(client, provider, pid):
    other = client.post("/api/projects", json={"name": "Beta"}).json()["id"]
    upload(client, other, "beta.txt", "The zebra protocol covers refunds.")
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    events_of(ask(client, conv, "What is the zebra protocol?"))
    assert "covers refunds" not in str(provider.requests)
    assert client.patch(f"/api/projects/{pid}", json={"linked_projects": [other]}).status_code == 200
    events_of(ask(client, conv, "Explain the zebra protocol?"))
    assert "covers refunds" in str(provider.requests) and "from linked project “Beta”" in str(provider.requests)
    back = client.post("/api/conversations", json={"project_id": other}).json()["id"]
    entry(client, pid, "founder_statement", "The yak ledger is private.")
    provider.requests.clear()
    events_of(ask(client, back, "What is the yak ledger?"))
    assert "is private" not in str(provider.requests)


def test_grounded_answers_need_sources_and_invented_labels_are_flagged(client, provider, pid):
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    r = ask(client, conv, "What is the lease term?", grounded=True)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_sources" and provider.requests == []
    upload(client, pid, "lease.txt", "The lease term is five years.")
    provider.responder = lambda b: "Five years [S1], renewable [S9]."
    events = events_of(ask(client, conv, "What is the lease term?", grounded=True))
    assert "ANSWER ONLY FROM THIS MATERIAL" in answering(provider)
    assert next(e for e in events if e["type"] == "citation_check")["unknown"] == ["S9"]


# --- Timeline, comparison, conflicts ---

def test_timeline_orders_dated_lines_and_skips_ambiguous_dates(client, pid):
    upload(client, pid, "log.txt", "Intro\nOn 5 March 2021 the pilot began.\nIn June 2019 the idea came up.\nPaid 03/04/2020.\nLaunch 2023-02-10.")
    events = [e for e in client.get(f"/api/projects/{pid}/chronology").json()["events"] if e["type"] == "mentioned"]
    assert [(e["date"], e["line"]) for e in events] == [("2019-06", 3), ("2021-03-05", 2), ("2023-02-10", 5)]


def test_versions_and_documents_can_be_compared(client, pid):
    doc = upload(client, pid, "plan.txt", "one\ntwo\nthree")
    upload(client, pid, "plan.txt", "one\n2\nthree")
    r = client.get(f"/api/projects/{pid}/compare", params={"left": doc, "right": doc, "left_version": 1}).json()
    assert (r["added"], r["removed"], r["identical"]) == (1, 1, False)
    assert "-two" in r["lines"] and "+2" in r["lines"]


def test_possible_conflicts_are_candidates_with_reasons(client, pid):
    if not semantic.available():
        pytest.skip("local embeddings not installed")
    upload(client, pid, "a.txt", "The driver commission is 20 percent of every fare.")
    upload(client, pid, "b.txt", "The driver commission is 25 percent of every fare.")
    pairs = client.get(f"/api/projects/{pid}/conflicts").json()["pairs"]
    assert pairs and pairs[0]["reasons"] == ["different figures"]


# --- Register ---

def test_replacing_a_decision_keeps_the_old_one_and_explains_the_change(client, provider, pid):
    first = entry(client, pid, text="We price rides at a flat fee.", rationale="Simple")
    second = entry(client, pid, text="We price rides by distance.", supersedes=first["id"], rationale="Flat fee lost money",
                   alternatives="Surge pricing", reconsider_if="Fuel doubles")
    chain = client.get(f"/api/projects/{pid}/entries/{second['id']}/history").json()
    assert [(e["text"], e["status"]) for e in chain] == [
        ("We price rides at a flat fee.", "superseded"), ("We price rides by distance.", "open")]
    entry(client, pid, text="Third", supersedes=first["id"], ok=422)  # replace the newer one instead
    assert client.delete(f"/api/projects/{pid}/entries/{first['id']}").status_code == 409
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    events_of(ask(client, conv, "How do we price rides?"))
    system = answering(provider)
    assert "SUPERSEDED OWNER DECISION" in system and "Reconsider if: Fuel doubles" in system


def test_register_rules(client, pid):
    entry(client, pid, decision_type="conditional", ok=422)  # condition missing
    entry(client, pid, decision_type="conditional", conditions="Funding closes")
    entry(client, pid, "parked", decision_type="final", ok=422)
    entry(client, pid, "parked", supersedes="x", ok=422)
    q = entry(client, pid, "question", "Which city?")
    assert client.patch(f"/api/projects/{pid}/entries/{q['id']}", json={"resolved": True}).json()["status"] == "resolved"
    d = entry(client, pid)
    assert client.patch(f"/api/projects/{pid}/entries/{d['id']}", json={"resolved": True}).status_code == 422
    for kind in ("decision", "priority", "founder_statement", "parked", "rejected"):
        with pytest.raises(projects.ProjectError):
            projects.add_entry(pid, {"kind": kind, "author": "ai", "text": "x", "owner_confirmed": True})


def test_brief_reports_records_without_promoting_advice(client, pid):
    entry(client, pid, "priority", "Win the airport contract")
    entry(client, pid, text="Hire two dispatchers", decision_type="conditional", conditions="Contract signed")
    projects.add_entry(pid, {"kind": "recommendation", "author": "ai", "text": "Buy a depot"})
    b = client.get(f"/api/projects/{pid}/brief").json()
    assert [d["text"] for d in b["decisions"]] == ["Hire two dispatchers"]
    assert [d["text"] for d in b["awaiting_decision"]] == ["Buy a depot"] and len(b["attention"]) == 2
    text = client.get(f"/api/projects/{pid}/brief.md").text
    assert "conditions: Contract signed" in text and "awaiting the owner's decision (not decisions)" in text


def test_brief_shows_dependencies_opportunities_gaps_and_links(client, pid):
    entry(client, pid, "dependency", "Dispatch app needs the maps contract")
    entry(client, pid, "opportunity", "Sell idle airport slots")
    other = client.post("/api/projects", json={"name": "Archive"}).json()["id"]
    entry(client, other, "risk", "Old permits lapse in March")
    client.patch(f"/api/projects/{pid}", json={"linked_projects": [other]})
    b = client.get(f"/api/projects/{pid}/brief?linked=true").json()
    assert b["dependencies"] and b["opportunities"] and b["relationships"]["uses"] == ["Archive"]
    assert b["linked"][0]["risks"][0]["text"] == "Old permits lapse in March"
    # The link is one way: the other project learns that it is used, not what this one holds
    back = client.get(f"/api/projects/{other}/brief?linked=true").json()
    assert back["linked"] == [] and back["relationships"]["uses"] == [] and len(back["relationships"]["used_by"]) == 1
    assert "## Opportunities (not commitments)" in client.get(f"/api/projects/{pid}/brief.md").text


# --- Project settings and budget ---

def test_project_budget_blocks_only_that_project(client, provider, pid):
    client.patch(f"/api/projects/{pid}", json={"budget": {"daily_usd": 0.001}})
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    r = ask(client, conv, "Hello there?")
    assert r.status_code == 402 and r.json()["detail"]["code"] == "project_daily_budget" and provider.requests == []
    outside = client.post("/api/conversations", json={}).json()["id"]
    assert ask(client, outside, "Hello there?").status_code == 200


def test_project_chairman_and_specialist(client, provider, pid):
    client.patch(f"/api/projects/{pid}", json={"chairman": OPUS, "specialists": {"strategy": NEON}})
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    r = client.post(f"/api/conversations/{conv}/estimate", json={"content": "Plan", "mode": "council"}).json()
    assert r["council"]["chairman_model"] == OPUS
    r = client.post(f"/api/conversations/{conv}/estimate", json={"content": "What is a niche?", "mode": "auto"}).json()
    assert r["council"]["council_models"] == [NEON]
    assert client.patch(f"/api/projects/{pid}", json={"chairman": "no/such"}).status_code == 422


def test_spending_is_reported_by_project(client, pid):
    conv = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    events_of(ask(client, conv, "Hello there?"))
    s = client.get("/api/spending").json()
    assert s["by_project"][0]["name"] == "Alpha" and s["by_project"][0]["total"] > 0
    assert s["by_source"][0]["name"] == "You"
