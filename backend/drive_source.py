"""Read-only import from the Google Drive folders the owner authorised for a project.

Signs in as a Google service account, which sees only what is shared with its
address, and asks for the read-only scope. A sync copies new and changed files
into the project as document versions, so councils work from a fixed, hashed
copy and never touch Drive. Nothing in Drive is ever changed, and a file that
disappears from Drive keeps its imported versions.

Syncs run only when the owner asks. There is no schedule.
"""

import asyncio
import json
import re
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from . import config, projects, safety
from .github_source import SourceError, signed_jwt

API = "https://www.googleapis.com/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
ID_RE = re.compile(r"^[A-Za-z0-9_\-]{10,120}$")
# Google's own formats have no original bytes; these exports are what gets stored
EXPORTS = {
    "application/vnd.google-apps.document": ("text/markdown", ".md"),
    "application/vnd.google-apps.spreadsheet": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
}
MAX_FILES = 5000
MAX_DEPTH = 15
_token: Dict[str, Any] = {}
_syncs: Dict[str, Dict[str, Any]] = {}  # project -> progress of the current or last sync
_tasks: set = set()


def _account() -> Dict[str, Any]:
    if not config.GOOGLE_SERVICE_ACCOUNT_JSON:
        raise SourceError("Google Drive is not connected. The connection is set up on the server (see docs/CONNECTIONS.md).")
    try:
        account = json.loads(config.GOOGLE_SERVICE_ACCOUNT_JSON)
        return {"email": account["client_email"], "key": account["private_key"]}
    except (ValueError, KeyError, TypeError):
        raise SourceError("The Google service account key set on the server can't be read.")


def configured() -> bool:
    return bool(config.GOOGLE_SERVICE_ACCOUNT_JSON)


def share_with() -> Optional[str]:
    """The address the owner shares a folder with."""
    try:
        return _account()["email"]
    except SourceError:
        return None


async def _access_token() -> str:
    if _token.get("expires", 0) > time.time() + 120:
        return _token["value"]
    account, now = _account(), int(time.time())
    assertion = signed_jwt({"iss": account["email"], "scope": SCOPE, "aud": TOKEN_URL, "iat": now, "exp": now + 3600}, account["key"])
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(TOKEN_URL, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    except httpx.HTTPError as e:
        raise SourceError(f"Google could not be reached ({type(e).__name__}).")
    if r.status_code != 200:
        raise SourceError("Google refused the service account's sign-in.")
    _token.update(value=r.json()["access_token"], expires=time.time() + int(r.json().get("expires_in", 3600)))
    return _token["value"]


def _problem(status: int) -> SourceError:
    if status in (403, 404):
        return SourceError("Google Drive has no such item, or it isn't shared with the service account.")
    return SourceError(f"Google Drive answered with HTTP {status}.")


async def _get(path: str, **params: Any) -> Dict[str, Any]:
    token = await _access_token()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.get(f"{API}{path}", params={"supportsAllDrives": "true", **params},
                                 headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        raise SourceError(f"Google Drive could not be reached ({type(e).__name__}).")
    if r.status_code != 200:
        raise _problem(r.status_code)
    return r.json()


def id_from(link_or_id: str) -> str:
    """A folder or file ID from a Drive link or a bare ID."""
    m = re.search(r"/(?:folders|d)/([A-Za-z0-9_\-]{10,})", link_or_id) or re.search(r"[?&]id=([A-Za-z0-9_\-]{10,})", link_or_id)
    value = m[1] if m else link_or_id.strip()
    if not ID_RE.match(value):
        raise SourceError("That is not a Google Drive link or ID.")
    return value


async def describe(link_or_id: str) -> Dict[str, Any]:
    item = await _get(f"/files/{id_from(link_or_id)}", fields="id,name,mimeType")
    return {"id": item["id"], "name": item["name"], "folder": item["mimeType"] == FOLDER}


async def list_shared() -> List[Dict[str, Any]]:
    """Folders shared with the service account, to pick from."""
    r = await _get("/files", q=f"mimeType = '{FOLDER}' and trashed = false", pageSize=200, fields="files(id,name)",
                   includeItemsFromAllDrives="true", corpora="allDrives")
    return [{"id": f["id"], "name": f["name"], "folder": True} for f in r.get("files", [])]


FIELDS = "id,name,mimeType,modifiedTime,size,md5Checksum,version,headRevisionId,webViewLink"


async def _walk(item: Dict[str, Any], progress: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every file under an authorised folder, with its folder path. Reports instead of hiding what a limit cuts off."""
    if not item.get("folder", True):
        return [{**await _get(f"/files/{item['id']}", fields=FIELDS), "path": ""}]
    found, queue, seen = [], [(item["id"], item["name"], 0)], set()
    while queue:
        folder, path, depth = queue.pop(0)
        if folder in seen:
            continue
        seen.add(folder)
        page = None
        while True:
            r = await _get("/files", q=f"'{folder}' in parents and trashed = false", pageSize=1000, fields=f"nextPageToken,files({FIELDS})",
                           includeItemsFromAllDrives="true", **({"pageToken": page} if page else {}))
            for f in r.get("files", []):
                if f["mimeType"] == FOLDER:
                    if depth < MAX_DEPTH:
                        queue.append((f["id"], f"{path}/{f['name']}", depth + 1))
                    else:
                        progress["skipped"].append({"name": f"{path}/{f['name']}", "reason": "folder is nested too deeply"})
                elif len(found) < MAX_FILES:
                    found.append({**f, "path": path})
                else:
                    progress["skipped"].append({"name": f"{path}/{f['name']}", "reason": f"more than {MAX_FILES:,} files"})
            page = r.get("nextPageToken")
            if not page:
                break
    return found


async def _download(f: Dict[str, Any], out) -> None:
    export = EXPORTS.get(f["mimeType"])
    path, params = (f"/files/{f['id']}/export", {"mimeType": export[0]}) if export else (f"/files/{f['id']}", {"alt": "media"})
    token = await _access_token()
    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("GET", f"{API}{path}", params={"supportsAllDrives": "true", **params},
                                 headers={"Authorization": f"Bearer {token}"}) as r:
            if r.status_code != 200:
                raise SourceError("Google can't export this file (it may be over Google's 10 MB export limit)."
                                  if export and r.status_code == 403 else str(_problem(r.status_code)))
            size = 0
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if size > config.MAX_DOCUMENT_BYTES:
                    raise SourceError("larger than the import limit")
                out.write(chunk)


def _target_name(f: Dict[str, Any]) -> str:
    name = re.sub(r"[/\\\x00-\x1f]", "_", f["name"]).strip() or "Untitled"
    export = EXPORTS.get(f["mimeType"])
    return name + export[1] if export and not name.lower().endswith(export[1]) else name


async def _sync(project_id: str, items: List[Dict[str, Any]], progress: Dict[str, Any], on_document) -> None:
    known = {}
    for d in projects.list_documents(project_id):
        origin = d["versions"][-1].get("origin") or {}
        if origin.get("type") == "google_drive":
            known[origin["file_id"]] = origin
    files = [f for item in items for f in await _walk(item, progress)]
    files = list({f["id"]: f for f in files}.values())
    progress.update(state="copying", total=len(files))
    for f in files:
        name, where = _target_name(f), f"{f['path']}/{f['name']}".lstrip("/")
        progress["done"] += 1
        progress["current"] = where
        was = known.get(f["id"])
        # Docs, Sheets and Slides have no revision ID here, so their change time and version number decide
        if was and was.get("modified_time") == f.get("modifiedTime") and was.get("drive_version") == f.get("version"):
            progress["unchanged"] += 1
            continue
        if safety.is_secret_path(f["name"]):
            progress["skipped"].append({"name": where, "reason": "this kind of file usually holds credentials"})
            continue
        if projects.document_kind(name) is None:
            progress["skipped"].append({"name": where, "reason": "this type of file can't be read"})
            continue
        try:
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as tmp:
                await _download(f, tmp)
                size = tmp.tell()
                tmp.seek(0)
                result = await asyncio.to_thread(
                    projects.import_document, project_id, name, tmp, f.get("modifiedTime"), None, size,
                    {"type": "google_drive", "file_id": f["id"], "revision_id": f.get("headRevisionId"), "drive_version": f.get("version"),
                     "modified_time": f.get("modifiedTime"), "web_link": f.get("webViewLink"), "folder": f["path"],
                     "exported_as": (EXPORTS.get(f["mimeType"]) or (None,))[0]})
            progress["unchanged" if result["status"] == "unchanged" else "imported"] += 1
            if result["status"] != "unchanged":
                await asyncio.to_thread(on_document, project_id, result["document"]["id"])
        except projects.StorageFull:
            raise SourceError("The disk is nearly full, so the sync stopped.")
        except (SourceError, projects.ProjectError, httpx.HTTPError) as e:
            progress["skipped"].append({"name": where, "reason": str(e) or type(e).__name__})


def status(project_id: str) -> Optional[Dict[str, Any]]:
    return _syncs.get(project_id)


def start_sync(project_id: str, on_document) -> Dict[str, Any]:
    """Copy new and changed files in the background. It continues with the app closed; run it again to resume after a restart."""
    if (_syncs.get(project_id) or {}).get("state") in ("listing", "copying"):
        return _syncs[project_id]
    items = projects.get_project(project_id)["connections"].get("google_drive") or []
    if not items:
        raise SourceError("No Google Drive folder is connected to this project.")
    progress = {"state": "listing", "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "total": None, "done": 0,
                "imported": 0, "unchanged": 0, "skipped": [], "current": None, "error": None}
    _syncs[project_id] = progress

    async def job():
        try:
            await _sync(project_id, items, progress, on_document)
            progress["state"] = "finished"
        except Exception as e:
            progress.update(state="failed", error=str(e) if isinstance(e, SourceError) else type(e).__name__)
        progress["current"] = None

    task = asyncio.create_task(job())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return progress
