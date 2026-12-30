"""API routes for connections, evidence packets, interrupted runs, transcription, ratings and model track records."""

import json
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import checkpoints, drive_source, github_source, knowledge, packets, performance, projects, runs, spending, storage, transcribe
from .github_source import SourceError

router = APIRouter(prefix="/api")


def _project(project_id: str) -> Dict[str, Any]:
    project = projects.get_project(project_id) if projects.is_valid_id(project_id) else None
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _failed(e: Exception, status: int = 422) -> HTTPException:
    return HTTPException(status_code=status, detail=str(e))


# --- Connections ----------------------------------------------------------------------------

@router.get("/connections")
async def connections():
    """Which connections the server has. Credentials are set on the server and never shown."""
    return {"github": {"connected": github_source.configured() is not None, "kind": github_source.configured()},
            "google_drive": {"connected": drive_source.configured(), "share_with": drive_source.share_with()}}


@router.get("/connections/github/repositories")
async def repositories():
    try:
        return await github_source.list_repositories()
    except SourceError as e:
        raise _failed(e, 502)


@router.get("/connections/google-drive/folders")
async def folders():
    try:
        return await drive_source.list_shared()
    except SourceError as e:
        raise _failed(e, 502)


class RepositoryIn(BaseModel):
    repo: str = Field(..., pattern=github_source.REPO_RE.pattern)
    branch: Optional[str] = Field(default=None, max_length=200)


class DriveIn(BaseModel):
    link: str = Field(..., min_length=5, max_length=500)


def _save_connections(project_id: str, kind: str, items: list) -> Dict[str, Any]:
    current = _project(project_id)["connections"]
    return projects.update_project(project_id, {"connections": {**current, kind: items}})["connections"]


@router.post("/projects/{project_id}/connections/github")
async def add_repository(project_id: str, body: RepositoryIn):
    """Authorise a repository for this project, read-only. Checked against GitHub first."""
    _project(project_id)
    try:
        found = await github_source.describe(body.repo, body.branch or None)
    except SourceError as e:
        raise _failed(e)
    kept = [r for r in _project(project_id)["connections"]["github"] if r["repo"].lower() != found["repo"].lower()]
    if len(kept) >= 10:
        raise HTTPException(status_code=422, detail="A project can have up to 10 repositories.")
    return _save_connections(project_id, "github", [*kept, found])


@router.delete("/projects/{project_id}/connections/github")
async def remove_repository(project_id: str, repo: str):
    kept = [r for r in _project(project_id)["connections"]["github"] if r["repo"].lower() != repo.lower()]
    saved = _save_connections(project_id, "github", kept)
    github_source.forget(repo)
    return saved


@router.post("/projects/{project_id}/connections/google-drive")
async def add_drive(project_id: str, body: DriveIn):
    _project(project_id)
    try:
        found = await drive_source.describe(body.link)
    except SourceError as e:
        raise _failed(e)
    kept = [d for d in _project(project_id)["connections"]["google_drive"] if d["id"] != found["id"]]
    return _save_connections(project_id, "google_drive", [*kept, found])


@router.delete("/projects/{project_id}/connections/google-drive")
async def remove_drive(project_id: str, id: str):
    """Stop reading a folder. Copies already imported stay until the owner deletes them."""
    return _save_connections(project_id, "google_drive", [d for d in _project(project_id)["connections"]["google_drive"] if d["id"] != id])


@router.post("/projects/{project_id}/connections/google-drive/sync")
async def sync_drive(project_id: str):
    _project(project_id)
    try:
        return drive_source.start_sync(project_id, knowledge.index_document)
    except SourceError as e:
        raise _failed(e)


@router.get("/projects/{project_id}/connections/google-drive/sync")
async def sync_status(project_id: str):
    _project(project_id)
    return drive_source.status(project_id)


# --- Reading pictures and scans ----------------------------------------------------------------

class TranscribeIn(BaseModel):
    idempotency_key: str = Field(..., pattern=r"^[A-Za-z0-9_-]{8,100}$")
    approved_max_usd: Optional[float] = Field(default=None, ge=0, le=100_000)


@router.post("/projects/{project_id}/documents/{document_id}/transcribe/estimate")
async def estimate_transcription(project_id: str, document_id: str):
    _project(project_id)
    try:
        p = await transcribe.plan(project_id, document_id)
    except projects.ProjectError as e:
        raise _failed(e)
    except spending.CostBoundError as e:
        raise _failed(e, 503)
    problem = spending.preview_problem(p["estimate"], project_id, p["budget"])
    return {"estimate": p["estimate"], "model": p["model"], "pages": sorted(p["pictures"]), "unsupported_pages": p["unsupported_pages"],
            "blocked": {"code": problem.code, "message": problem.message} if problem else None}


@router.post("/projects/{project_id}/documents/{document_id}/transcribe")
async def run_transcription(project_id: str, document_id: str, body: TranscribeIn):
    _project(project_id)
    try:
        return await transcribe.run(project_id, document_id, body.idempotency_key, body.approved_max_usd)
    except projects.ProjectError as e:
        raise _failed(e)
    except spending.CostBoundError as e:
        raise _failed(e, 503)
    except spending.SpendingBlocked as e:
        raise HTTPException(status_code=e.status, detail=e.detail())


# --- Evidence packets -----------------------------------------------------------------------------

def _packet(packet_id: str) -> Dict[str, Any]:
    packet = packets.load(packet_id)
    if packet is None:
        raise HTTPException(status_code=404, detail="Evidence packet not found")
    return packet


@router.get("/packets/{packet_id}")
async def get_packet(packet_id: str):
    """The manifest: what was given, looked up and shared. Texts are fetched one at a time."""
    packet = _packet(packet_id)
    return {**{k: v for k, v in packet.items() if k != "texts"}, "coverage": packets.Packet(packet).coverage()}


@router.get("/packets/{packet_id}/texts/{digest}")
async def get_packet_text(packet_id: str, digest: str):
    text = _packet(packet_id)["texts"].get(digest)
    if text is None:
        raise HTTPException(status_code=404, detail="Not in this packet")
    return PlainTextResponse(text)


@router.get("/packets/{packet_id}/download")
async def download_packet(packet_id: str):
    return Response(json.dumps(_packet(packet_id), ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="evidence-{packet_id}.json"'})


# --- Interrupted runs --------------------------------------------------------------------------------

@router.post("/conversations/{conversation_id}/resume/estimate")
async def estimate_resume(conversation_id: str, body: Optional[runs.ExceptionRequest] = None):
    return await runs.estimate_resume(conversation_id, body)


@router.post("/conversations/{conversation_id}/resume")
async def resume(conversation_id: str, body: runs.ResumeRequest):
    """Finish an interrupted run in the background. The conversation shows it as active until it is done."""
    return {"run_id": (await runs.start_resume(conversation_id, body))["run_id"]}


@router.delete("/conversations/{conversation_id}/resume")
async def discard(conversation_id: str):
    conversation = storage.get_conversation(conversation_id)
    saved = runs.interrupted(conversation) if conversation else None
    if saved:
        checkpoints.delete(saved["run_id"])
    return {"discarded": bool(saved)}


# --- The owner's ratings and model track records --------------------------------------------------------

class RatingIn(BaseModel):
    value: Optional[Literal[-1, 1]] = None
    best: Optional[str] = Field(default=None, max_length=200)  # the member whose answer the owner found best


@router.put("/conversations/{conversation_id}/messages/{index}/rating")
async def rate(conversation_id: str, index: int, body: RatingIn):
    try:
        return storage.set_rating(conversation_id, index, body.model_dump(exclude_none=True))
    except (ValueError, IndexError) as e:
        raise _failed(e, 404)


@router.get("/performance")
def model_performance():  # not async: it reads every conversation, so it runs beside other requests
    return performance.report()
