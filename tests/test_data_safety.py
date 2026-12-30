"""What happens when something stops halfway: imports, restores, the search index, conversation files, synced folders.

A killed process is simulated by an exception that no handler in the app
catches, after which the code that runs at the next start is called.
"""

import asyncio
import json
import os
import threading
import time
from pathlib import Path

import httpx
import pytest

from backend import backup, config, drive_source, extract, knowledge, projects, storage
from conftest import new_conversation, new_key
from test_audit import _seed_data, backup_dir  # noqa: F401 (a fixture)
from test_projects import make_project, project_conversation, upload
from test_sources import DOCX, drive  # noqa: F401 (a fixture)


class Killed(BaseException):
    """The process ends here."""


# --- Imports ---------------------------------------------------------------------------------

def _folder(pid, document_id):
    return Path(config.PROJECTS_DIR) / pid / "documents" / document_id


def test_an_import_cut_off_after_storing_the_file_does_not_block_later_versions(client, monkeypatch):
    pid = make_project(client)
    doc = upload(client, pid, "plan.txt", b"first").json()["document"]
    write = projects._write_json
    monkeypatch.setattr(projects, "_write_json", lambda path, data: (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):
        projects.import_document(pid, "plan.txt", b"second, never recorded")
    monkeypatch.setattr(projects, "_write_json", write)
    assert (_folder(pid, doc["id"]) / "v2").read_bytes() == b"second, never recorded"

    r = upload(client, pid, "plan.txt", b"third").json()
    assert (r["status"], r["version"]) == ("new_version", 3)
    assert (_folder(pid, doc["id"]) / "v2").read_bytes() == b"second, never recorded"  # originals are never overwritten
    assert projects.read_version(pid, doc["id"], 3) == b"third"
    assert [v["version"] for v in projects.get_document(pid, doc["id"])["versions"]] == [1, 3]


def test_taking_text_out_of_a_large_file_does_not_hold_up_the_project(client, monkeypatch):
    pid = make_project(client)
    free = []

    def slow(path, kind, target):
        other = threading.Thread(target=lambda: (projects._lock.acquire(timeout=2) and (free.append(True), projects._lock.release())))
        other.start()
        other.join()
        raise extract.Unreadable("damaged")
    monkeypatch.setattr(extract, "write_text", slow)
    r = upload(client, pid, "report.pdf", b"%PDF-1.7 synthetic").json()
    assert free == [True]
    assert r["document"]["versions"][0]["text"] == {"error": "damaged"}
    assert not list((Path(config.PROJECTS_DIR) / ".incoming").iterdir())


# --- The conversation list ----------------------------------------------------------------------

def test_the_conversation_list_follows_every_change(client):
    cid = new_conversation(client)

    def listed():
        return next(c for c in client.get("/api/conversations").json() if c["id"] == cid)
    assert (listed()["title"], listed()["message_count"]) == ("New Conversation", 0)
    storage.add_user_message(cid, "hello")
    storage.update_conversation_title(cid, "Renamed")
    assert (listed()["title"], listed()["message_count"]) == ("Renamed", 1)
    next(c for c in storage.list_conversations() if c["id"] == cid)["title"] = "changed by a caller"
    assert listed()["title"] == "Renamed"
    broken = Path(config.DATA_DIR) / "broken.json"
    broken.write_text('["not a conversation"]')
    try:
        assert listed()["title"] == "Renamed"
    finally:
        broken.unlink()


# --- Restores ---------------------------------------------------------------------------------------

def _state():
    """Every stored file of the current data, with its content."""
    out = {}
    for key, path in backup._targets().items():
        for f in [path] if path.is_file() else sorted(path.rglob("*")):
            if f.is_file() and ".incoming" not in f.parts and key != "spending.db":
                out[f"{key}/{f.relative_to(path)}"] = f.read_bytes()
    return out


@pytest.mark.parametrize("ending", [OSError, Killed])
def test_a_restore_happens_completely_or_not_at_all(client, backup_dir, monkeypatch, ending):  # noqa: F811
    _, _, cid = _seed_data(client)
    snap = backup.create_snapshot("manual")["name"]
    storage.add_user_message(cid, "written after the snapshot")
    before, real = _state(), os.replace

    for step in range(1, 40):
        calls = [0]

        def replace(src, dst):
            # Only the moves of whole folders and files, not the small notes the app keeps about them
            if ".tmp-" not in str(src) and backup.SWAP.exists():
                calls[0] += 1
                if calls[0] == step:
                    raise ending("simulated")
            return real(src, dst)
        backup.stage_restore("snapshot", name=snap)
        monkeypatch.setattr(os, "replace", replace)
        try:
            result = backup.apply_pending_restore()
        except Killed:
            result = None
        monkeypatch.setattr(os, "replace", real)
        if result and "error" not in result:
            break  # every move was made
        if ending is Killed:
            result = backup.startup_checks()["restored"]  # the next start
            assert "interrupted" in result["error"]
        assert _state() == before, f"stopped at move {step}"
        assert not backup.SWAP.exists() and backup.pending_restore() is None
        assert all(s["reason"] == "manual" or s["reason"].startswith("before-") and "restore" not in s["reason"] for s in backup.list_snapshots())
        assert backup.startup_checks()["restored"] is None  # and it isn't tried again
    else:
        raise AssertionError("the restore never finished")
    assert step > 4  # it did stop at several different places
    assert [m["content"] for m in storage.get_conversation(cid)["messages"]] == ["remember this"]
    kept = json.loads((backup_dir / result["previous_data"] / "conversations" / f"{cid}.json").read_text())
    assert kept["messages"][-1]["content"] == "written after the snapshot"
    assert not list(backup.DATA_ROOT.glob(".restore-*"))


def test_a_restore_that_cannot_be_undone_stops_the_app(client, backup_dir, monkeypatch):  # noqa: F811
    _seed_data(client)
    backup.stage_restore("snapshot", name=backup.create_snapshot("manual")["name"])
    real, before = os.replace, _state()

    def broken_disk(src, dst):
        if ".tmp-" not in str(src) and backup.SWAP.exists() and "before-restore" not in str(dst):
            raise OSError("disk error")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", broken_disk)
    for _ in range(2):  # and again at every start until the disk works
        with pytest.raises(backup.MixedData, match="could not be undone"):
            backup.startup_checks()
    monkeypatch.setattr(os, "replace", real)
    assert "interrupted" in backup.startup_checks()["restored"]["error"]
    assert _state() == before


def test_a_restore_cut_off_while_its_last_note_is_written_is_undone(client, backup_dir, monkeypatch):  # noqa: F811
    _seed_data(client)
    backup.stage_restore("snapshot", name=backup.create_snapshot("manual")["name"])
    before, real = _state(), os.replace

    def replace(src, dst):
        if str(dst).endswith("snapshot.json") and "before-restore" in str(dst):
            (Path(dst).parent / ".tmp-left.part").write_bytes(b"{")  # what a killed process leaves
            raise Killed()
        return real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(Killed):
        backup.apply_pending_restore()
    monkeypatch.setattr(os, "replace", real)
    assert "interrupted" in backup.startup_checks()["restored"]["error"]
    assert _state() == before and not backup.SWAP.exists()


def test_a_backup_without_conversations_can_be_restored_or_undone(client, backup_dir, monkeypatch):  # noqa: F811
    client.get("/api/spending")
    settings = client.get("/api/settings")
    assert settings.status_code == 200
    archive = backup.build_archive()
    _, _, cid = _seed_data(client)
    before, real = _state(), backup.fsync_dir
    backup.stage_restore("archive", upload=archive)

    def cut_off(path):
        if backup.SWAP.exists():
            raise Killed()  # after every move
        real(path)
    monkeypatch.setattr(backup, "fsync_dir", cut_off)
    with pytest.raises(Killed):
        backup.apply_pending_restore()
    monkeypatch.setattr(backup, "fsync_dir", real)
    assert "interrupted" in backup.startup_checks()["restored"]["error"]
    assert _state() == before and storage.get_conversation(cid)


def test_a_backup_made_while_the_app_is_in_use_is_accepted(client, backup_dir, monkeypatch):  # noqa: F811
    _, _, cid = _seed_data(client)
    gone = new_conversation(client)
    real = backup.zipfile.ZipInfo.from_file

    def meanwhile(path, name, **kw):
        if cid in name:
            storage.update_conversation_title(cid, "changed while the backup was made")
            if os.path.exists(storage.get_conversation_path(gone)):
                os.unlink(storage.get_conversation_path(gone))
        return real(path, name, **kw)
    monkeypatch.setattr(backup.zipfile.ZipInfo, "from_file", staticmethod(meanwhile))
    archive = backup.build_archive()
    info = backup.verify_archive(archive)  # hashes match the very bytes inside
    assert info["files"] >= 4
    archive.unlink()


# --- The search index ----------------------------------------------------------------------------------

@pytest.fixture
def slow_index(monkeypatch):
    """The index is built in the background, one source at a time, each waiting for a signal."""
    go, real = threading.Event(), knowledge._insert_all

    def insert(conn, rows):
        assert go.wait(10)
        real(conn, rows)
    monkeypatch.setattr(knowledge, "_insert_all", insert)
    yield go
    go.set()
    if knowledge._builder:
        knowledge._builder.join(10)


def test_a_question_waits_for_the_index_instead_of_missing_the_project(client, provider, slow_index):
    slow_index.set()
    pid = make_project(client)
    upload(client, pid, "lease.txt", b"The depot lease ends in March.")
    cid = project_conversation(client, pid)
    knowledge.reset_for_tests()
    slow_index.clear()

    began = time.time()
    knowledge.ensure_ready(wait=0.2)
    assert time.time() - began < 2  # the app starts; the rest goes on in the background
    r = client.post(f"/api/conversations/{cid}/message/stream", json={"content": "When does the lease end?", "idempotency_key": new_key()})
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "index_building")
    assert client.post(f"/api/conversations/{cid}/estimate", json={"content": "When does the lease end?"}).json()["blocked"]["code"] == "index_building"
    r = client.get(f"/api/projects/{pid}/search", params={"q": "lease"})
    assert r.status_code == 503 and "being rebuilt" in r.json()["detail"]
    assert provider.requests == [] and storage.get_conversation(cid)["messages"] == []

    slow_index.set()
    knowledge._builder.join(10)
    assert client.get(f"/api/projects/{pid}/search", params={"q": "lease"}).json()


def test_an_index_that_was_not_finished_is_built_again(client, monkeypatch):
    pid = make_project(client)
    upload(client, pid, "a.txt", b"The first file mentions herons.")
    upload(client, pid, "b.txt", b"The second file mentions otters.")
    knowledge.reset_for_tests()
    real, count = knowledge._insert_all, [0]

    def dies(conn, rows):
        count[0] += 1
        if count[0] == 2:
            raise Killed()
        real(conn, rows)
    monkeypatch.setattr(knowledge, "_insert_all", dies)
    with pytest.raises(Killed):
        knowledge._connect()
    monkeypatch.setattr(knowledge, "_insert_all", real)
    knowledge._ready = False  # the next start, with the unfinished file still there
    knowledge.ensure_ready()
    found = {w: len(client.get(f"/api/projects/{pid}/search", params={"q": w}).json()) for w in ("herons", "otters")}
    assert found == {"herons": 1, "otters": 1}


def test_a_source_that_cannot_be_indexed_keeps_nothing_else_out_and_is_tried_again(client, monkeypatch):
    pid = make_project(client)
    real = knowledge._insert_all

    def picky(conn, rows):
        rows = list(rows)
        if any("cursed" in r[5] for r in rows):
            raise ValueError("synthetic")
        real(conn, rows)
    monkeypatch.setattr(knowledge, "_insert_all", picky)
    assert "next restart" in upload(client, pid, "a.txt", b"a cursed heron").json()["warning"]
    upload(client, pid, "b.txt", b"an ordinary otter")
    knowledge._ready = False  # restart: still can't be indexed, but the rest is
    knowledge.ensure_ready()
    assert client.get(f"/api/projects/{pid}/search", params={"q": "otter"}).json()
    monkeypatch.setattr(knowledge, "_insert_all", real)
    with pytest.raises(ValueError):
        monkeypatch.setattr(knowledge, "_insert_all", picky)
        knowledge.index_document(pid, projects.list_documents(pid)[0]["id"])
    monkeypatch.setattr(knowledge, "_insert_all", real)
    knowledge._ready = False  # and the warning keeps its promise
    knowledge.ensure_ready()
    assert client.get(f"/api/projects/{pid}/search", params={"q": "heron"}).json()


def test_what_a_crash_left_out_of_the_index_is_added_at_the_next_start_and_nothing_else(client, monkeypatch):
    pid = make_project(client)
    upload(client, pid, "old.txt", b"The harbour ramp opens at nine.")
    gone = upload(client, pid, "gone.txt", b"The badger yard.").json()["document"]["id"]
    projects.import_document(pid, "lease.txt", b"The walrus depot lease ends in March.")  # killed before it was indexed
    projects.delete_document(pid, gone)  # killed before it was taken out
    assert knowledge.search(pid, "badger") and not knowledge.search(pid, "walrus")
    real, indexed = knowledge.index_document, []
    monkeypatch.setattr(knowledge, "index_document", lambda *a: (indexed.append(a), real(*a)))

    knowledge._ready = False
    knowledge.ensure_ready()
    assert knowledge.search(pid, "walrus") and knowledge.search(pid, "harbour") and not knowledge.search(pid, "badger")
    assert len(indexed) == 1  # a start doesn't cost a whole rebuild
    knowledge._ready = False
    knowledge.ensure_ready()
    assert len(indexed) == 1


def test_a_chat_export_with_half_an_emoji_is_searchable(client):
    pid = make_project(client)
    r = upload(client, pid, "chat.json", b'{"messages": [{"role": "user", "content": "The heron depot \\ud83d"}]}').json()
    assert "warning" not in r and knowledge.search(pid, "heron")


def test_searching_does_not_wait_for_an_import(client, slow_index):
    slow_index.set()
    pid = make_project(client)
    upload(client, pid, "lease.txt", b"The depot lease ends in March.")
    projects.import_document(pid, "large.txt", b"A very large archive about herons.")
    large = next(d["id"] for d in projects.list_documents(pid) if d["filename"] == "large.txt")
    slow_index.clear()
    writer = threading.Thread(target=knowledge.index_document, args=(pid, large))
    writer.start()
    try:
        began = time.time()
        assert knowledge.search(pid, "lease")
        assert time.time() - began < 2 and writer.is_alive()
    finally:
        slow_index.set()
        writer.join(10)
    assert knowledge.search(pid, "herons")


# --- Google Drive (simulated) -----------------------------------------------------------------------------------

@pytest.fixture
def folder(client, provider, drive, monkeypatch):  # noqa: F811
    """One plain file in one connected folder. `replies` answers its downloads in turn, the last one for good."""
    monkeypatch.setattr(drive_source, "PAUSES", (0, 0, 0))
    state = {"downloads": 0, "replies": [httpx.Response(200, content=b"Fares rose.")],
             "file": {"id": "plainfile01", "name": "fares.txt", "mimeType": "text/plain", "modifiedTime": "2026-12-01T00:00:00Z",
                      "version": "1", "md5Checksum": "aa", "size": "11"}}

    def web(request):
        path = request.url.path
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3600})
        if path.endswith("/files/plainfile01"):
            state["downloads"] += 1
            return state["replies"].pop(0) if len(state["replies"]) > 1 else state["replies"][0]
        return httpx.Response(200, json={"files": [state["file"]]}) if path.endswith("/files") else httpx.Response(404, json={})
    provider.web = web
    state["project"] = make_project(client)

    def sync():
        progress = {"imported": 0, "unchanged": 0, "skipped": [], "done": 0}
        asyncio.run(drive_source._sync(state["project"], [{"id": "folder00001", "name": "Research"}], progress, knowledge.index_document))
        return progress
    state["sync"] = sync
    return state


def refusal(reason, status=403):
    return httpx.Response(status, json={"error": {"code": status, "errors": [{"reason": reason}], "status": "PERMISSION_DENIED"}})


def test_a_file_renamed_in_drive_is_renamed_here_without_a_new_copy(folder):
    assert folder["sync"]()["imported"] == 1
    folder["file"].update(name="fares-2026.txt", version="2", modifiedTime="2026-12-02T00:00:00Z")
    for _ in range(2):
        assert folder["sync"]()["unchanged"] == 1
        assert folder["downloads"] == 1
    [doc] = projects.list_documents(folder["project"])
    assert doc["filename"] == "fares-2026.txt" and len(doc["versions"]) == 1
    origin = doc["versions"][0]["origin"]
    assert origin["drive_version"] == "1"  # where the stored copy came from is not rewritten
    assert origin["seen"]["drive_version"] == "2"
    folder["file"].update(version="3", md5Checksum="bb")
    folder["replies"][:] = [httpx.Response(200, content=b"Fares rose again.")]
    assert folder["sync"]()["imported"] == 1
    assert len(projects.list_documents(folder["project"])[0]["versions"]) == 2


def test_drive_being_busy_is_waited_out(folder):
    folder["replies"][:] = [refusal("userRateLimitExceeded"), httpx.Response(429), httpx.Response(200, content=b"Fares rose.")]
    assert folder["sync"]()["imported"] == 1
    assert folder["downloads"] == 3
    folder["file"].update(version="2", md5Checksum="bb")
    folder["replies"][:] = [refusal("rateLimitExceeded")]
    [skipped] = folder["sync"]()["skipped"]
    assert "Sync again later" in skipped["reason"]
    assert folder["downloads"] == 3 + 4  # it does give up


@pytest.mark.parametrize("reason, says", [
    ("accessNotConfigured", "isn't switched on"), ("cannotDownloadFile", "doesn't allow copies"),
    ("exportSizeLimitExceeded", "10 MB"), ("insufficientFilePermissions", "isn't shared")])
def test_drive_refusals_say_what_is_wrong(folder, reason, says):
    folder["replies"][:] = [refusal(reason)]
    [skipped] = folder["sync"]()["skipped"]
    assert says in skipped["reason"] and folder["downloads"] == 1


def test_a_synced_file_that_cannot_be_indexed_does_not_stop_the_sync(folder, monkeypatch):
    monkeypatch.setattr(knowledge, "_insert_all", lambda *_: (_ for _ in ()).throw(OSError("synthetic")))
    result = folder["sync"]()
    assert result["imported"] == 1 and "can't be searched until" in result["skipped"][0]["reason"]


def test_a_damaged_file_in_drive_does_not_stop_the_sync(folder, monkeypatch):
    broken = bytearray(DOCX)
    folder["file"].update(name="contract.docx")
    folder["replies"][:] = [httpx.Response(200, content=bytes(broken[:60] + b"\xff" * 40 + broken[100:]))]
    result = folder["sync"]()
    assert result["imported"] == 1 and result["skipped"] == []
    [doc] = projects.list_documents(folder["project"])
    assert "could not be read" in doc["versions"][-1]["text"]["error"]  # kept, and listed as unread
    folder["file"].update(version="2", md5Checksum="bb")
    monkeypatch.setattr(projects, "import_document", lambda *a, **k: (_ for _ in ()).throw(TypeError("synthetic")))
    assert "could not be copied" in folder["sync"]()["skipped"][0]["reason"]
