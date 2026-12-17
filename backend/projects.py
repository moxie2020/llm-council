"""Project workspaces: instructions, original documents and knowledge entries.

Layout (under PROJECTS_DIR, on the persistent disk):

    {project_id}/project.json                   name, description, instructions (+ history), settings
    {project_id}/entries.json                   knowledge entries (typed, attributed)
    {project_id}/documents/{doc_id}/meta.json   filename, versions, hashes, dates
    {project_id}/documents/{doc_id}/v{n}        the uploaded bytes, verbatim

Originals are never rewritten: a changed upload becomes a new version and
earlier versions stay readable. Nothing here generates or stores summaries.
"""

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import MAX_DOCUMENT_BYTES, PROJECTS_DIR

ALLOWED_EXTENSIONS = {".md": "markdown", ".markdown": "markdown", ".txt": "text", ".json": "json"}

# Knowledge entry kinds. Original source material is the document library itself.
ENTRY_KINDS = {
    "decision": "Owner decision",
    "recommendation": "AI recommendation",
    "hypothesis": "Working hypothesis",
    "rejected": "Rejected proposal",
    "question": "Unresolved question",
}
# Who may create each kind
OWNER_KINDS = {"decision", "hypothesis", "rejected", "question"}
AI_KINDS = {"recommendation", "hypothesis", "question"}

MAX_INSTRUCTIONS = 20_000
DEFAULT_RETRIEVAL = {"enabled": True, "max_context_chars": 12_000}

_lock = threading.RLock()


class ProjectError(ValueError):
    """A request that breaks a project rule (reported to the owner as 422)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_valid_id(value: Any) -> bool:
    try:
        return str(uuid.UUID(str(value))) == value
    except (ValueError, TypeError):
        return False


def _dir(project_id: str) -> Path:
    if not is_valid_id(project_id):
        raise ProjectError("Invalid project id")
    return Path(PROJECTS_DIR) / project_id


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path) as f:
        return json.load(f)


# --- Projects -----------------------------------------------------------------

def list_projects() -> List[Dict[str, Any]]:
    root = Path(PROJECTS_DIR)
    if not root.exists():
        return []
    out = []
    for child in root.iterdir():
        project = _read_json(child / "project.json") if is_valid_id(child.name) else None
        if project:
            out.append(project)
    return sorted(out, key=lambda p: p["name"].lower())


def get_project(project_id: str) -> Optional[Dict[str, Any]]:
    if not is_valid_id(project_id):
        return None
    project = _read_json(_dir(project_id) / "project.json")
    if project:
        project["retrieval"] = {**DEFAULT_RETRIEVAL, **(project.get("retrieval") or {})}
    return project


def create_project(name: str, description: str = "", instructions: str = "") -> Dict[str, Any]:
    with _lock:
        project_id = str(uuid.uuid4())
        now = _now()
        project = {
            "id": project_id,
            "name": name,
            "description": description,
            "instructions": instructions,
            "instructions_history": [{"text": instructions, "saved_at": now}] if instructions else [],
            "retrieval": dict(DEFAULT_RETRIEVAL),
            "created_at": now,
            "updated_at": now,
        }
        _write_json(_dir(project_id) / "project.json", project)
        _write_json(_dir(project_id) / "entries.json", [])
        return project


def update_project(project_id: str, changes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Update name/description/instructions/retrieval. Every instructions change is kept in history."""
    with _lock:
        project = get_project(project_id)
        if project is None:
            return None
        now = _now()
        if "instructions" in changes and changes["instructions"] != project.get("instructions"):
            if len(changes["instructions"]) > MAX_INSTRUCTIONS:
                raise ProjectError(f"Instructions are limited to {MAX_INSTRUCTIONS:,} characters.")
            project["instructions"] = changes["instructions"]
            project.setdefault("instructions_history", []).append({"text": changes["instructions"], "saved_at": now})
        for key in ("name", "description"):
            if key in changes:
                project[key] = changes[key]
        if "retrieval" in changes:
            project["retrieval"] = {**project["retrieval"], **changes["retrieval"]}
        project["updated_at"] = now
        _write_json(_dir(project_id) / "project.json", project)
        return project


def delete_project(project_id: str) -> bool:
    """Only an empty project (no documents or entries) can be deleted; callers check conversations."""
    with _lock:
        if get_project(project_id) is None:
            return False
        if list_documents(project_id) or _read_json(_dir(project_id) / "entries.json", []):
            raise ProjectError("Delete or export this project's documents and knowledge entries first.")
        shutil.rmtree(_dir(project_id))
        return True


# --- Documents ----------------------------------------------------------------

def document_kind(filename: str) -> Optional[str]:
    return ALLOWED_EXTENSIONS.get(os.path.splitext(filename.lower())[1])


def _doc_dir(project_id: str, document_id: str) -> Path:
    if not is_valid_id(document_id):
        raise ProjectError("Invalid document id")
    return _dir(project_id) / "documents" / document_id


def list_documents(project_id: str) -> List[Dict[str, Any]]:
    root = _dir(project_id) / "documents"
    if not root.exists():
        return []
    docs = [_read_json(d / "meta.json") for d in root.iterdir() if is_valid_id(d.name)]
    return sorted([d for d in docs if d], key=lambda d: d["filename"].lower())


def get_document(project_id: str, document_id: str) -> Optional[Dict[str, Any]]:
    if not is_valid_id(document_id) or not is_valid_id(project_id):
        return None
    return _read_json(_doc_dir(project_id, document_id) / "meta.json")


def read_version(project_id: str, document_id: str, version: Optional[int] = None) -> Optional[bytes]:
    meta = get_document(project_id, document_id)
    if meta is None:
        return None
    number = version or meta["versions"][-1]["version"]
    if not any(v["version"] == number for v in meta["versions"]):
        return None
    with open(_doc_dir(project_id, document_id) / f"v{number}", "rb") as f:
        return f.read()


def validate_upload(filename: str, data: bytes) -> str:
    """Return the decoded text, or raise ProjectError. The bytes are stored unchanged."""
    kind = document_kind(filename)
    if kind is None:
        raise ProjectError("Only Markdown (.md), text (.txt) and JSON (.json) files can be imported.")
    if not data:
        raise ProjectError(f"{filename} is empty.")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ProjectError(f"{filename} is larger than the {MAX_DOCUMENT_BYTES // 1024:,} KB import limit.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ProjectError(f"{filename} is not UTF-8 text.")
    if kind == "json":
        try:
            json.loads(text)
        except ValueError as e:
            raise ProjectError(f"{filename} is not valid JSON ({e}).")
    return text


def import_document(
    project_id: str,
    filename: str,
    data: bytes,
    source_modified_at: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """
    Store an upload verbatim. A file whose name matches an existing document
    becomes its next version; an identical re-upload is recognised and not
    duplicated. Returns {'document', 'version', 'status': created|new_version|unchanged}.
    """
    if get_project(project_id) is None:
        raise ProjectError("Project not found")
    filename = os.path.basename(filename.replace("\\", "/")).strip()[:200]
    if not filename:
        raise ProjectError("A file name is required.")
    validate_upload(filename, data)
    digest = hashlib.sha256(data).hexdigest()
    with _lock:
        existing = next((d for d in list_documents(project_id) if d["filename"] == filename), None)
        now = _now()
        if existing and existing["versions"][-1]["sha256"] == digest:
            return {"document": existing, "version": existing["versions"][-1]["version"], "status": "unchanged"}
        meta = existing or {
            "id": str(uuid.uuid4()),
            "filename": filename,
            "kind": document_kind(filename),
            "created_at": now,
            "versions": [],
        }
        number = (meta["versions"][-1]["version"] + 1) if meta["versions"] else 1
        folder = _doc_dir(project_id, meta["id"])
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / f"v{number}", "wb") as f:
            f.write(data)
        meta["versions"].append({
            "version": number,
            "sha256": digest,
            "size": len(data),
            "uploaded_at": now,
            "source_modified_at": source_modified_at,
            "note": note,
        })
        meta["updated_at"] = now
        _write_json(folder / "meta.json", meta)
        return {"document": meta, "version": number, "status": "new_version" if existing else "created"}


def delete_document(project_id: str, document_id: str) -> bool:
    with _lock:
        folder = _doc_dir(project_id, document_id)
        if not (folder / "meta.json").exists():
            return False
        shutil.rmtree(folder)
        return True


# --- Knowledge entries -----------------------------------------------------------

def list_entries(project_id: str) -> List[Dict[str, Any]]:
    """Entries with derived status: a recommendation is 'decided' or 'rejected' only by an owner entry based on it."""
    entries = _read_json(_dir(project_id) / "entries.json", [])
    followups: Dict[str, List[Dict[str, Any]]] = {}
    for e in entries:
        if e.get("based_on"):
            followups.setdefault(e["based_on"], []).append(e)
    for e in entries:
        refs = followups.get(e["id"], [])
        e["followed_by"] = [{"id": f["id"], "kind": f["kind"]} for f in refs]
        status = "open"
        for f in refs:
            if f["author"] == "owner" and f["kind"] == "decision":
                status = "decided"
            elif f["author"] == "owner" and f["kind"] == "rejected" and status != "decided":
                status = "rejected"
        e["status"] = status
    return entries


def get_entry(project_id: str, entry_id: str) -> Optional[Dict[str, Any]]:
    return next((e for e in list_entries(project_id) if e["id"] == entry_id), None)


def _save_entries(project_id: str, entries: List[Dict[str, Any]]) -> None:
    clean = [{k: v for k, v in e.items() if k not in ("status", "followed_by")} for e in entries]
    _write_json(_dir(project_id) / "entries.json", clean)


def add_entry(project_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """
    Append an entry. Rules enforced here, whatever the caller:
    - decisions are owner-authored and explicitly confirmed by the owner;
    - AI-authored entries are only recommendations, hypotheses or questions;
    - a 'based_on' reference must name an existing entry in this project.
    """
    kind, author = entry["kind"], entry["author"]
    if kind not in ENTRY_KINDS:
        raise ProjectError(f"Unknown entry kind: {kind}")
    if author == "ai" and kind not in AI_KINDS:
        raise ProjectError(
            "AI output can be saved as a recommendation, hypothesis or question, never as a decision or "
            "rejection. Record your own decision instead."
        )
    if author == "owner" and kind not in OWNER_KINDS:
        raise ProjectError("Recommendations are captured from AI output; record your own decision instead.")
    if kind == "decision" and entry.get("owner_confirmed") is not True:
        raise ProjectError("A decision must be confirmed by the owner.")
    with _lock:
        if get_project(project_id) is None:
            raise ProjectError("Project not found")
        entries = _read_json(_dir(project_id) / "entries.json", [])
        if entry.get("based_on") and not any(e["id"] == entry["based_on"] for e in entries):
            raise ProjectError("The entry this is based on does not exist in this project.")
        record = {"id": str(uuid.uuid4()), "created_at": _now(), **entry}
        entries.append(record)
        _save_entries(project_id, entries)
        return get_entry(project_id, record["id"])


def update_entry(project_id: str, entry_id: str, changes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Owners may edit their own text; AI-authored text is a verbatim quote and only its note can change."""
    with _lock:
        entries = _read_json(_dir(project_id) / "entries.json", [])
        entry = next((e for e in entries if e["id"] == entry_id), None)
        if entry is None:
            return None
        if "text" in changes and changes["text"] != entry["text"]:
            if entry["author"] != "owner":
                raise ProjectError("AI-authored text is a verbatim quote and cannot be edited. Add a note instead.")
            entry.setdefault("history", []).append({"text": entry["text"], "replaced_at": _now()})
            entry["text"] = changes["text"]
        if "note" in changes:
            entry["note"] = changes["note"]
        entry["updated_at"] = _now()
        _save_entries(project_id, entries)
        return get_entry(project_id, entry_id)


def delete_entry(project_id: str, entry_id: str) -> bool:
    with _lock:
        entries = _read_json(_dir(project_id) / "entries.json", [])
        if any(e.get("based_on") == entry_id for e in entries):
            raise ProjectError("Other entries are based on this one. Delete those first.")
        kept = [e for e in entries if e["id"] != entry_id]
        if len(kept) == len(entries):
            return False
        _save_entries(project_id, kept)
        return True


# --- Quoting AI output ------------------------------------------------------------

def message_part_text(message: Dict[str, Any], part: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The exact stored text of one part of an assistant message, with its
    attribution: {'text', 'model', 'label'}. part: {type: stage1|stage3|round_response|
    round_synthesis, model?, round?}.
    """
    kind = part.get("type")
    if kind == "stage1":
        r = next((r for r in message.get("stage1") or [] if r["model"] == part.get("model")), None)
        return r and {"text": r["response"], "model": r["model"], "label": "Stage 1 answer"}
    if kind == "stage3":
        s = message.get("stage3")
        return s and {"text": s["response"], "model": s["model"], "label": "Chairman synthesis"}
    rounds = message.get("rounds") or []
    number = part.get("round")
    rnd = next((r for r in rounds if r.get("number") == number), None)
    if rnd is None:
        return None
    if kind == "round_synthesis":
        s = rnd.get("synthesis")
        return s and {"text": s["response"], "model": s["model"], "label": f"Round {number} synthesis"}
    if kind == "round_response":
        r = next((r for r in rnd["responses"] if r["model"] == part.get("model")), None)
        return r and {"text": r["response"], "model": r["model"], "label": f"Round {number} {rnd['kind']}"}
    return None


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()
