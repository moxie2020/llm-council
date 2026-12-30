"""Project workspaces: instructions, original documents and knowledge entries.

Layout (under PROJECTS_DIR, on the persistent disk):

    {project_id}/project.json                   name, description, instructions (+ history), settings
    {project_id}/entries.json                   knowledge entries (typed, attributed)
    {project_id}/documents/{doc_id}/meta.json   filename, versions, hashes, dates
    {project_id}/documents/{doc_id}/v{n}        the uploaded bytes, verbatim

Originals are never rewritten: a changed upload becomes a new version and
earlier versions stay readable. Nothing here generates or stores summaries.
"""

import codecs
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Union

from . import config, extract
from .config import PROJECTS_DIR
from .durable import JsonCache, atomic_write_json, fsync_dir

CODE_EXTENSIONS = """.py .js .jsx .ts .tsx .mjs .cjs .java .kt .kts .swift .go .rs .rb .php .c .h .cc .cpp .hpp .cs .scala .dart
.sql .sh .bash .ps1 .html .css .scss .less .vue .svelte .xml .yaml .yml .toml .ini .cfg .conf .tf .gradle .graphql .proto
.ipynb .r .lua .diff .patch""".split()
ALLOWED_EXTENSIONS = {
    ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".csv": "text", ".tsv": "text", ".log": "text", ".vtt": "text",
    ".srt": "text", ".json": "json", ".jsonl": "text", ".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx",
    **{e: "image" for e in extract.IMAGE_TYPES}, **{e: "code" for e in CODE_EXTENSIONS},
}
# Stored as they are; the text that is searched and sent to models is derived and kept next to them
BINARY_KINDS = {"pdf", "docx", "xlsx", "image"}

# Knowledge entry kinds. Original source material is the document library itself.
ENTRY_KINDS = {
    "decision": "Owner decision",
    "recommendation": "AI recommendation",
    "hypothesis": "Working hypothesis",
    "rejected": "Rejected proposal",
    "question": "Unresolved question",
    "founder_statement": "Owner statement",
    "assumption": "Working assumption",
    "parked": "Parked idea",
    "conflict": "Unresolved conflict",
    "risk": "Risk",
    "priority": "Approved priority",
    "opportunity": "Opportunity",
    "dependency": "Dependency",
}
# Who may create each kind
OWNER_KINDS = set(ENTRY_KINDS) - {"recommendation"}
AI_KINDS = {"recommendation", "hypothesis", "question", "assumption", "conflict", "risk", "opportunity", "dependency"}

# A decision is final unless the owner says otherwise
DECISION_TYPES = {"final": "Final", "conditional": "Conditional", "delegated": "Delegated"}
# Optional owner-written context on an entry
DETAIL_FIELDS = ("rationale", "alternatives", "evidence", "evidence_against", "reconsider_if", "conditions", "delegate")
# Kinds that stay open until the owner marks them resolved
RESOLVABLE = {"question", "conflict", "risk", "assumption", "parked", "priority", "hypothesis", "opportunity", "dependency"}

MAX_INSTRUCTIONS = 20_000
SOURCE_STATE = ("modified_time", "drive_version", "md5", "folder")  # what a source says about a file besides its bytes
# max_context_chars None = decided per question (see scope.py)
DEFAULT_RETRIEVAL = {"enabled": True, "max_context_chars": None}
_OLD_DEFAULT_CHARS = 12_000  # written into every project by earlier versions, so it never was a choice

# Per-project overrides; None / empty = use the council's or the app's setting
PROJECT_SETTINGS: Dict[str, Any] = {
    "profile": None,       # intelligence profile
    "efforts": {},         # member -> reasoning effort
    "chairman": None,      # chairman model
    "specialists": {},     # research | engineering | strategy -> model
    "budget": {"daily_usd": None, "monthly_usd": None},
    # Sources the owner authorised for this project, read-only: {"github": [{"repo", "branch"}], "google_drive": [{"id", "name"}]}
    "connections": {"github": [], "google_drive": []},
    "investigation": "auto",  # auto | none | quick | standard | deep
    "approach": None,      # research approach: economical | hybrid | independent
    "resources": None,     # resource profile: economy | balanced | deep | exceptional
}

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
    atomic_write_json(str(path), data)


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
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
        if project["retrieval"]["max_context_chars"] == _OLD_DEFAULT_CHARS:
            project["retrieval"]["max_context_chars"] = None
        for key, default in PROJECT_SETTINGS.items():
            project.setdefault(key, json.loads(json.dumps(default)))
        project.setdefault("linked_projects", [])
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
        if "linked_projects" in changes:
            links = list(dict.fromkeys(changes["linked_projects"]))
            if project_id in links or any(get_project(i) is None for i in links):
                raise ProjectError("Linked projects must be other existing projects.")
            project["linked_projects"] = links
        for key in PROJECT_SETTINGS:
            if key in changes:
                project[key] = changes[key]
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


_metas = JsonCache()


def list_documents(project_id: str) -> List[Dict[str, Any]]:
    """Every document's record. They are shared: to change one, read it with get_document."""
    root = _dir(project_id) / "documents"
    docs = []
    for d in root.iterdir() if root.exists() else ():
        if is_valid_id(d.name):
            try:
                docs.append(dict(_metas.get(str(d / "meta.json"))))
            except FileNotFoundError:
                continue  # an import that never finished
    return sorted(docs, key=lambda d: d["filename"].lower())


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


class StorageFull(ProjectError):
    """The data disk is too full to accept this import safely."""


CHUNK = 1024 * 1024


def _check_name(filename: str) -> str:
    filename = os.path.basename((filename or "").replace("\\", "/")).strip()[:200]
    if not filename:
        raise ProjectError("A file name is required.")
    if document_kind(filename) is None:
        raise ProjectError("This type of file can't be imported. Accepted: Markdown, text, CSV, JSON, PDF, Word (.docx), "
                           "Excel (.xlsx), images (PNG, JPEG, WebP, GIF) and source code.")
    return filename


def ensure_space(expected_bytes: int) -> None:
    root = Path(PROJECTS_DIR)
    root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(root).free
    if free - expected_bytes < config.MIN_FREE_DISK_BYTES:
        raise StorageFull(
            f"Not enough free space on the data disk ({free // (1024 * 1024):,} MB free; "
            f"{config.MIN_FREE_DISK_BYTES // (1024 * 1024):,} MB is kept in reserve). "
            "Increase the disk size in Render or remove old document versions."
        )


def _receive(filename: str, stream: BinaryIO, expected_bytes: Optional[int]) -> Dict[str, Any]:
    """
    Copy an upload to a temporary file on the data disk in 1 MB chunks,
    hashing it and checking it is UTF-8 on the way. Memory use does not
    depend on the file size. Returns {'path', 'size', 'sha256', 'lines', 'json_validated'}.
    """
    limit = config.MAX_DOCUMENT_BYTES
    if expected_bytes is not None and expected_bytes > limit:
        raise ProjectError(f"{filename} is larger than the {limit // (1024 * 1024):,} MB import limit.")
    ensure_space(expected_bytes if expected_bytes is not None else limit)
    incoming = Path(PROJECTS_DIR) / ".incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=incoming, prefix="upload-")
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    size = lines = 0
    last = b""
    binary = document_kind(filename) in BINARY_KINDS
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise ProjectError(f"{filename} is larger than the {limit // (1024 * 1024):,} MB import limit.")
                if binary:
                    if size == len(chunk) and not chunk.startswith(extract.SIGNATURES[document_kind(filename)]):
                        raise ProjectError(f"{filename} is not really a {document_kind(filename)} file.")
                    digest.update(chunk)
                    out.write(chunk)
                    continue
                try:
                    decoder.decode(chunk)
                except UnicodeDecodeError:
                    raise ProjectError(f"{filename} is not UTF-8 text.")
                digest.update(chunk)
                lines += chunk.count(b"\n")
                last = chunk[-1:]
                out.write(chunk)
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                raise ProjectError(f"{filename} is not UTF-8 text.")
            out.flush()
            os.fsync(out.fileno())
        if size == 0:
            raise ProjectError(f"{filename} is empty.")
        json_validated = None
        if document_kind(filename) == "json":
            if size <= config.MAX_JSON_PARSE_BYTES:
                try:
                    with open(tmp, encoding="utf-8-sig") as f:
                        json.load(f)
                except ValueError as e:
                    raise ProjectError(f"{filename} is not valid JSON ({e}).")
                json_validated = True
            else:
                json_validated = False  # stored verbatim; searched as text
        return {"path": tmp, "size": size, "sha256": digest.hexdigest(),
                "lines": None if binary else lines + (0 if last == b"\n" else 1), "json_validated": json_validated}
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def validate_upload(filename: str, data: bytes) -> str:
    """Return the decoded text, or raise ProjectError (small in-memory uploads only)."""
    filename = _check_name(filename)
    received = _receive(filename, io.BytesIO(data), len(data))
    os.unlink(received["path"])
    return data.decode("utf-8-sig")


def import_document(
    project_id: str,
    filename: str,
    data: Union[bytes, BinaryIO],
    source_modified_at: Optional[str] = None,
    note: str = "",
    expected_bytes: Optional[int] = None,
    origin: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Store an upload verbatim. A file whose name matches an existing document
    becomes its next version; an identical re-upload is recognised and not
    duplicated. `data` may be bytes or a binary stream (streamed in chunks).
    `origin` records where the bytes came from: {'type': 'upload'} today;
    a future read-only Google Drive sync would pass
    {'type': 'google_drive', 'file_id', 'revision_id', 'modified_time', 'web_link'}.
    Returns {'document', 'version', 'status': created|new_version|unchanged}.
    """
    if get_project(project_id) is None:
        raise ProjectError("Project not found")
    filename = _check_name(filename)
    if isinstance(data, (bytes, bytearray)):
        expected_bytes, data = len(data), io.BytesIO(bytes(data))
    received = _receive(filename, data, expected_bytes)
    kind, derived, text = document_kind(filename), f"{received['path']}.txt", None
    try:
        with _lock:
            current = _unchanged(project_id, filename, origin, received["sha256"])
        if current:
            return current
        # Taking the text out of a large file is slow, so other work on the project goes on meanwhile
        if kind in extract.READERS:
            try:
                text = extract.write_text(Path(received["path"]), kind, Path(derived))
            except extract.Unreadable as e:
                text = {"error": str(e)}
        elif kind == "image":
            text = {"error": "A picture. Ask a model to read it to make it searchable."}
        with _lock:
            current = _unchanged(project_id, filename, origin, received["sha256"])
            if current:
                return current
            existing, now = _stored(project_id, filename, origin), _now()
            meta = existing or {
                "id": str(uuid.uuid4()),
                "filename": filename,
                "kind": kind,
                "created_at": now,
                "versions": [],
            }
            number = (meta["versions"][-1]["version"] + 1) if meta["versions"] else 1
            folder = _doc_dir(project_id, meta["id"])
            folder.mkdir(parents=True, exist_ok=True)
            # A crash after storing a file but before recording it leaves a file nobody lists. Originals are
            # never overwritten, and one left behind must not stop later versions, so its number is skipped.
            while (folder / f"v{number}").exists():
                number += 1
            target = folder / f"v{number}"
            if os.path.exists(derived):
                os.replace(derived, folder / f"v{number}.txt")
            os.replace(received["path"], target)
            os.chmod(target, 0o444)  # originals are read-only once stored
            fsync_dir(str(folder))
            version = {
                "version": number,
                "sha256": received["sha256"],
                "size": received["size"],
                "lines": received["lines"],
                "uploaded_at": now,
                "source_modified_at": source_modified_at,
                "note": note,
                "origin": origin or {"type": "upload"},
            }
            if received["json_validated"] is not None:
                version["json_validated"] = received["json_validated"]
            if text is not None:
                version["lines"] = text.pop("lines", version["lines"])
                version["text"] = text
            meta["filename"] = filename  # a file renamed at its source keeps its history
            meta["versions"].append(version)
            meta["updated_at"] = now
            _write_json(folder / "meta.json", meta)
            return {"document": meta, "version": number, "status": "new_version" if existing else "created"}
    finally:
        for left in (received["path"], derived):
            if os.path.exists(left):
                os.unlink(left)


def _stored(project_id: str, filename: str, origin: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The document these bytes would be a new version of."""
    found = next((d for d in list_documents(project_id) if _same_source(d, filename, origin)), None)
    return get_document(project_id, found["id"]) if found else None


def _unchanged(project_id: str, filename: str, origin: Optional[Dict[str, Any]], sha256: str) -> Optional[Dict[str, Any]]:
    """The import result if the newest stored version has exactly these bytes, else None."""
    existing = _stored(project_id, filename, origin)
    if existing is None or existing["versions"][-1]["sha256"] != sha256:
        return None
    return {"document": still_current(project_id, existing["id"], filename, origin),
            "version": existing["versions"][-1]["version"], "status": "unchanged"}


def still_current(project_id: str, document_id: str, filename: str, origin: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    The source still has the bytes we stored. Keep its present name, and what it
    said about the file ('seen'), so the next sync needn't fetch it again.
    """
    with _lock:
        meta = get_document(project_id, document_id)
        latest = meta["versions"][-1]
        was = latest.get("origin") or {"type": "upload"}
        seen = {k: v for k, v in (origin or {}).items() if k in SOURCE_STATE}
        if meta["filename"] != filename or (seen and seen != was.get("seen")):
            meta["filename"] = filename
            if seen:
                latest["origin"] = {**was, "seen": seen}
            _write_json(_doc_dir(project_id, document_id) / "meta.json", meta)
        return meta


def _same_source(document: Dict[str, Any], filename: str, origin: Optional[Dict[str, Any]]) -> bool:
    """Whether new bytes are a new version of this document: same Drive file, or an upload with the same name."""
    was = document["versions"][-1].get("origin") or {"type": "upload"}
    origin = origin or {"type": "upload"}
    if was.get("type") != origin["type"]:
        return False
    return was.get("file_id") == origin["file_id"] if origin.get("file_id") else document["filename"] == filename


def save_transcript(project_id: str, document_id: str, version: int, text: str, info: Dict[str, Any]) -> Dict[str, Any]:
    """
    Text a model read from a picture or a scanned page: derived, labelled as
    such, and never mixed into the original. For a PDF it follows the text layer.
    """
    with _lock:
        meta = get_document(project_id, document_id)
        entry = next(v for v in meta["versions"] if v["version"] == version)
        path = _doc_dir(project_id, document_id) / f"v{version}.txt"
        before = path.read_text(encoding="utf-8") if path.exists() else ""
        combined = (before.rstrip() + "\n\n" if before else "") + text.rstrip() + "\n"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(combined, encoding="utf-8")
        os.replace(tmp, path)
        old = entry.get("text") or {}
        read = set(info.get("pages_read") or [])
        entry["text"] = {**{k: v for k, v in old.items() if k != "error"}, "chars": len(combined),
                         "transcripts": [*(old.get("transcripts") or []), info]}
        if old.get("unread_pages"):
            entry["text"]["unread_pages"] = [n for n in old["unread_pages"] if n not in read]
        entry["lines"] = combined.count("\n")
        _write_json(_doc_dir(project_id, document_id) / "meta.json", meta)
        return meta


def text_path(project_id: str, document_id: str, version: Optional[int] = None) -> Optional[Path]:
    """The file holding a version's readable text: the original itself for text files. None if there is none."""
    path = version_path(project_id, document_id, version)
    if path is None or get_document(project_id, document_id)["kind"] not in BINARY_KINDS:
        return path
    derived = path.with_name(path.name + ".txt")
    return derived if derived.exists() else None


def clean_incoming() -> None:
    """Remove partial uploads left by an interrupted request or restart."""
    shutil.rmtree(Path(PROJECTS_DIR) / ".incoming", ignore_errors=True)


def version_path(project_id: str, document_id: str, version: Optional[int] = None) -> Optional[Path]:
    meta = get_document(project_id, document_id)
    if meta is None:
        return None
    number = version or meta["versions"][-1]["version"]
    if not any(v["version"] == number for v in meta["versions"]):
        return None
    return _doc_dir(project_id, document_id) / f"v{number}"


def iter_lines(path: Path, max_piece: int = 256 * 1024):
    """
    Yield (line_number, text) for a stored version without loading it whole.
    Line endings are kept exactly. A very long line is yielded in pieces
    that share its line number.
    """
    line_no = 1
    first = True
    with open(path, "rb") as f:
        while True:
            raw = f.readline(max_piece)
            if not raw:
                break
            if first:
                raw = raw[3:] if raw.startswith(codecs.BOM_UTF8) else raw
                first = False
            # A piece may end inside a multi-byte character; complete it
            while True:
                try:
                    text = raw.decode("utf-8")
                    break
                except UnicodeDecodeError as e:
                    if e.start < len(raw) - 3:
                        raise
                    more = f.read(1)
                    if not more:
                        raise
                    raw += more
            yield line_no, text
            if text.endswith("\n"):
                line_no += 1


def read_lines(project_id: str, document_id: str, version: Optional[int], start_line: int, max_lines: int,
               max_chars: int = 2_000_000, start_char: int = 1) -> Optional[Dict[str, Any]]:
    """A window of a stored version's exact text, by line number. `start_char` starts inside the first line, to read on in a very long one."""
    if version_path(project_id, document_id, version) is None:
        return None
    path = text_path(project_id, document_id, version)
    if path is None:
        return {"text": "", "start_line": start_line, "end_line": start_line - 1, "more": False, "truncated_lines": []}
    parts, end_line, chars, more, truncated, skip = [], start_line - 1, 0, False, [], start_char - 1
    for line_no, text in iter_lines(path):
        if line_no < start_line:
            continue
        if skip and line_no == start_line:
            text, skip = text[skip:], max(0, skip - len(text))
            if not text:
                continue
        if line_no != end_line:  # a new line starts here: the only place a window may end
            if line_no >= start_line + max_lines or (chars >= max_chars and parts):
                more = True
                break
            end_line = line_no
        elif chars >= max_chars:
            # One line longer than the window: show its start, say so, skip the rest
            if not truncated or truncated[-1] != line_no:
                truncated.append(line_no)
            continue
        parts.append(text)
        chars += len(text)
    return {"text": "".join(parts), "start_line": start_line, "end_line": end_line, "more": more,
            "truncated_lines": truncated}


def set_collection(project_id: str, document_id: str, collection: str) -> Optional[Dict[str, Any]]:
    """File a document under a named collection ("" = none). The document itself is untouched."""
    with _lock:
        meta = get_document(project_id, document_id)
        if meta is None:
            return None
        meta["collection"] = collection
        _write_json(_doc_dir(project_id, document_id) / "meta.json", meta)
        return get_document(project_id, document_id)


def delete_document(project_id: str, document_id: str) -> bool:
    with _lock:
        folder = _doc_dir(project_id, document_id)
        if not (folder / "meta.json").exists():
            return False
        shutil.rmtree(folder)
        return True


# --- Knowledge entries -----------------------------------------------------------

def entries_path(project_id: str) -> Path:
    return _dir(project_id) / "entries.json"


def list_entries(project_id: str) -> List[Dict[str, Any]]:
    """Entries with derived status: a recommendation is 'decided' or 'rejected' only by an owner entry based on it."""
    entries = _read_json(_dir(project_id) / "entries.json", [])
    superseded = {e["supersedes"]: e["id"] for e in entries if e.get("supersedes")}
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
        if e["id"] in superseded:
            status = "superseded"
            e["superseded_by"] = superseded[e["id"]]
        elif e["kind"] in RESOLVABLE and e.get("resolved_at"):
            status = "resolved"
        e["status"] = status
    return entries


def decision_history(project_id: str, entry_id: str) -> List[Dict[str, Any]]:
    """
    How an entry came about and changed: everything linked to it by "based on"
    or "supersedes", oldest first. Superseded entries are never removed.
    """
    entries = {e["id"]: e for e in list_entries(project_id)}
    if entry_id not in entries:
        return []
    links: Dict[str, set] = {i: set() for i in entries}
    for e in entries.values():
        for other in (e.get("based_on"), e.get("supersedes")):
            if other in entries:
                links[e["id"]].add(other)
                links[other].add(e["id"])
    seen, queue = {entry_id}, [entry_id]
    while queue:
        for other in links[queue.pop()] - seen:
            seen.add(other)
            queue.append(other)
    return [e for e in entries.values() if e["id"] in seen]  # stored order is chronological


def get_entry(project_id: str, entry_id: str) -> Optional[Dict[str, Any]]:
    return next((e for e in list_entries(project_id) if e["id"] == entry_id), None)


def _save_entries(project_id: str, entries: List[Dict[str, Any]]) -> None:
    clean = [{k: v for k, v in e.items() if k not in ("status", "followed_by", "superseded_by")} for e in entries]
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
    if entry.get("decision_type") and (kind != "decision" or entry["decision_type"] not in DECISION_TYPES):
        raise ProjectError("Only a decision can be final, conditional or delegated.")
    if entry.get("decision_type") == "conditional" and not (entry.get("conditions") or "").strip():
        raise ProjectError("Say what a conditional decision depends on.")
    if entry.get("supersedes") and (author != "owner" or kind != "decision"):
        raise ProjectError("Only a new owner decision can replace an earlier decision.")
    with _lock:
        if get_project(project_id) is None:
            raise ProjectError("Project not found")
        entries = _read_json(_dir(project_id) / "entries.json", [])
        if entry.get("based_on") and not any(e["id"] == entry["based_on"] for e in entries):
            raise ProjectError("The entry this is based on does not exist in this project.")
        if entry.get("supersedes"):
            old = next((e for e in entries if e["id"] == entry["supersedes"]), None)
            if old is None or old["kind"] != "decision":
                raise ProjectError("The decision being replaced does not exist in this project.")
            if any(e.get("supersedes") == old["id"] for e in entries):
                raise ProjectError("That decision was already replaced. Replace the newer one instead.")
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
        for field in DETAIL_FIELDS:
            if field in changes and changes[field] != entry.get(field):
                if entry["author"] != "owner":
                    raise ProjectError("Only the note can be changed on an entry captured from AI output.")
                if entry.get(field):
                    entry.setdefault("history", []).append(
                        {"field": field, "text": entry[field], "replaced_at": _now()})
                entry[field] = changes[field]
        if "resolved" in changes:
            if entry["kind"] not in RESOLVABLE:
                raise ProjectError("This kind of entry can't be marked resolved. Record a new decision instead.")
            if changes["resolved"]:
                entry.setdefault("resolved_at", _now())
            else:
                entry.pop("resolved_at", None)
        entry["updated_at"] = _now()
        _save_entries(project_id, entries)
        return get_entry(project_id, entry_id)


def delete_entry(project_id: str, entry_id: str) -> bool:
    with _lock:
        entries = _read_json(_dir(project_id) / "entries.json", [])
        if any(entry_id in (e.get("based_on"), e.get("supersedes")) for e in entries):
            raise ProjectError("Other entries are based on this one or replace it. Delete those first.")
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
    if kind == "research":
        r = message.get("research")
        return r and {"text": r["report"], "model": r["researcher"], "label": "Research report"}
    if kind == "research_check":
        r = (message.get("research") or {}).get("check") or {}
        return {"text": r["response"], "model": r["model"], "label": "Research check"} if r.get("response") else None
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
