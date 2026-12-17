"""FastAPI backend for LLM Council."""

from fastapi import FastAPI, HTTPException, Request, Form, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, HTMLResponse, RedirectResponse, JSONResponse, FileResponse, Response
from urllib.parse import quote
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Literal
from html import escape
import os
import re
import uuid
import json
import asyncio
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from starlette.background import BackgroundTask

from contextlib import asynccontextmanager
from starlette.concurrency import run_in_threadpool
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import storage, auth, settings_store, models_catalog, spending, projects, knowledge, export, config, backup
from .run_context import current_run, current_project_text
from .config import CORS_ORIGINS, FRONTEND_DIST, MAX_COUNCIL_SIZE
from .council import (
    MODES, ROUND_KINDS, MAX_ROUNDS, generate_conversation_title, stage1_collect_responses,
    stage2_collect_rankings, stage3_synthesize_final, calculate_aggregate_rankings, dissent_record, run_round,
)

@asynccontextmanager
async def lifespan(_app):
    # Before anything opens the data: refuse to run without the persistent
    # disk (when required), apply a restore the owner queued, and snapshot
    # the data before a new app version first touches it.
    global STARTUP_STATUS
    STARTUP_STATUS = backup.startup_checks()
    projects.clean_incoming()
    # Runs that were in progress when the server stopped can't be resumed;
    # their in-flight calls stay counted at their upper bound.
    recovered = spending.recover_interrupted()
    if recovered:
        print(f"Marked {recovered} interrupted council run(s) after restart")
    # The search index is derived data: (re)built from the stored files if missing
    try:
        knowledge.ensure_ready()
    except Exception as e:  # search degrades; stored data is unaffected
        print(f"Knowledge index unavailable: {e}")
    yield


STARTUP_STATUS: Dict[str, Any] = {}

app = FastAPI(title="LLM Council API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

# Paths reachable without logging in
PUBLIC_PATHS = {"/login", "/api/health", "/favicon.ico", "/vite.svg"}


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
UPLOAD_PATH_RE = re.compile(r"^/api/projects/[^/]+/documents/?$")
UPLOAD_OVERHEAD_BYTES = 64 * 1024  # multipart framing and the form's other fields


def _same_origin(request: Request) -> bool:
    """True unless the browser says the request came from another site."""
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        # No usable Origin. Browsers send "Origin: null" on same-origin form
        # posts under some referrer policies (and from sandboxed frames), so
        # decide by Sec-Fetch-Site, which every current browser sends.
        return request.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
    if origin in CORS_ORIGINS:
        return True
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return origin.split("://", 1)[-1].rstrip("/") == host.split(",")[0].strip()


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Gate every route behind the owner's password, except login and health."""
    path = request.url.path
    if request.method not in SAFE_METHODS and not _same_origin(request):
        # Cross-site form posts and fetches are refused outright (defence in
        # depth on top of the SameSite=Lax session cookie), including /login.
        return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    if request.method != "OPTIONS" and path not in PUBLIC_PATHS:
        if not auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
    if request.method == "POST" and UPLOAD_PATH_RE.match(path):
        # Refuse an oversized upload before its body is read or spooled
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > config.MAX_DOCUMENT_BYTES + UPLOAD_OVERHEAD_BYTES:
            return JSONResponse({"detail": f"The file is larger than the "
                                 f"{config.MAX_DOCUMENT_BYTES // (1024 * 1024):,} MB import limit."}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")  # nothing is sent to other sites
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# CORS only matters for local development, where Vite runs on another port.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


LOGIN_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>LLM Council - Sign in</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f7fa; padding: 16px; }}
  form {{ width: 100%; max-width: 380px; background: #fff; padding: 28px 24px; border-radius: 12px;
         box-shadow: 0 2px 12px rgba(0,0,0,.08); }}
  h1 {{ margin: 0 0 20px; font-size: 22px; color: #333; }}
  label {{ display: block; font-size: 14px; color: #555; margin-bottom: 8px; }}
  input {{ width: 100%; font-size: 16px; padding: 14px; border: 1px solid #ccc; border-radius: 8px; }}
  button {{ width: 100%; margin-top: 16px; font-size: 16px; padding: 14px; border: 0; border-radius: 8px;
           background: #4a90e2; color: #fff; font-weight: 600; }}
  .error {{ color: #c0392b; font-size: 14px; margin: 0 0 14px; }}
</style>
</head>
<body>
<form method="post" action="/login">
  <h1>LLM Council</h1>
  {error}
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">Sign in</button>
</form>
</body>
</html>"""


def _login_page(error: str = "", status_code: int = 200) -> HTMLResponse:
    error_html = f'<p class="error">{escape(error)}</p>' if error else ""
    return HTMLResponse(LOGIN_PAGE.format(error=error_html), status_code=status_code)


@app.get("/login")
async def login_form(request: Request):
    if auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME)):
        return RedirectResponse("/", status_code=303)
    if not auth.auth_configured():
        return _login_page("Sign-in is disabled: COUNCIL_PASSWORD is not set on the server.", 503)
    return _login_page()


@app.post("/login")
async def login(request: Request, password: str = Form(...)):
    ip = auth.client_ip(request.headers, request.client.host if request.client else None)
    if not auth.auth_configured():
        return _login_page("Sign-in is disabled: COUNCIL_PASSWORD is not set on the server.", 503)
    if auth.is_locked_out(ip):
        return _login_page("Too many failed attempts. Try again in 15 minutes.", 429)
    if not auth.check_password(password):
        auth.record_failure(ip)
        return _login_page("Incorrect password.", 401)

    auth.clear_failures(ip)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.create_session_token(),
        max_age=auth.SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    return response


@app.post("/logout")
async def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


class CreateConversationRequest(BaseModel):
    """Request to create a new conversation, optionally inside a project."""
    project_id: Optional[str] = None


class SendMessageRequest(BaseModel):
    """Request to send a message in a conversation."""
    content: str = Field(..., min_length=1, max_length=100_000)
    # Unique per submission: a repeated key is rejected, never run twice
    idempotency_key: str = Field(..., pattern=r"^[A-Za-z0-9_-]{8,100}$")
    # The estimate the user approved (required above the confirmation threshold)
    approved_max_usd: Optional[float] = Field(default=None, ge=0, le=100_000)
    mode: Literal["single", "comparison", "council", "extended"] = "council"
    # Single mode only: the model that answers (defaults to the chairman)
    single_model: Optional[str] = Field(default=None, max_length=200)


class EstimateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=100_000)
    mode: Literal["single", "comparison", "council", "extended"] = "council"
    single_model: Optional[str] = Field(default=None, max_length=200)


class RoundRequest(BaseModel):
    kind: Literal["rebuttal", "reconsideration"]


class RunRoundRequest(RoundRequest):
    idempotency_key: str = Field(..., pattern=r"^[A-Za-z0-9_-]{8,100}$")
    # Rounds always need explicit approval of their own estimate
    approved_max_usd: Optional[float] = Field(default=None, ge=0, le=100_000)


class PerspectiveIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    instructions: str = Field(..., min_length=1, max_length=4000)


class SpendingLimitsIn(BaseModel):
    confirm_threshold_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    per_request_limit_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    daily_limit_usd: Optional[float] = Field(default=None, ge=0, le=10_000)
    monthly_limit_usd: Optional[float] = Field(default=None, ge=0, le=100_000)
    always_confirm: Optional[bool] = None
    timezone: Optional[str] = Field(default=None, max_length=64)
    stage1_max_tokens: Optional[int] = Field(default=None, ge=256, le=128_000)
    stage2_max_tokens: Optional[int] = Field(default=None, ge=256, le=128_000)
    stage3_max_tokens: Optional[int] = Field(default=None, ge=256, le=128_000)
    round_max_tokens: Optional[int] = Field(default=None, ge=256, le=128_000)
    title_max_tokens: Optional[int] = Field(default=None, ge=10, le=200)


class ConversationMetadata(BaseModel):
    """Conversation metadata for list view."""
    id: str
    created_at: str
    title: str
    message_count: int
    project_id: Optional[str] = None


class Conversation(BaseModel):
    """Full conversation with all messages."""
    id: str
    created_at: str
    title: str
    messages: List[Dict[str, Any]]
    project_id: Optional[str] = None
    costs: List[Dict[str, Any]] = Field(default_factory=list)
    active_run: Optional[Dict[str, Any]] = None


# --- Council configuration & model catalog ---------------------------------

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:]{0,199}$")


class CouncilConfigIn(BaseModel):
    """A named council configuration as submitted by the settings screen."""
    name: str = Field(..., min_length=1, max_length=60)
    council_models: List[str] = Field(..., min_length=1, max_length=MAX_COUNCIL_SIZE)
    chairman_model: str = Field(..., min_length=1, max_length=200)
    reasoning: Dict[str, Literal["low", "medium", "high"]] = Field(default_factory=dict)
    # Member model ID -> perspective ID from the perspective library
    perspectives: Dict[str, str] = Field(default_factory=dict)


class UiPrefsIn(BaseModel):
    theme: Optional[Literal["system", "light", "dark"]] = None
    expand_stages: Optional[Literal["final_only", "all"]] = None
    default_mode: Optional[Literal["single", "comparison", "council", "extended"]] = None


class ValidateModelsIn(BaseModel):
    models: List[str] = Field(..., min_length=1, max_length=50)


async def _validate_config(config: CouncilConfigIn) -> Dict[str, Any]:
    """
    Check a configuration's shape and every model against the live catalog.
    Raises 422 listing exactly what is wrong; never swaps in another model.
    Returns a dict with a 'warning' if the catalog could not be reached.
    """
    data = config.model_dump()
    data["name"] = data["name"].strip()
    models = [m.strip() for m in data["council_models"]]
    chairman = data["chairman_model"].strip()
    data["council_models"], data["chairman_model"] = models, chairman

    problems = []
    if not data["name"]:
        problems.append("Name is required.")
    if len(set(models)) != len(models):
        problems.append("Each council member may appear only once.")
    bad_ids = [m for m in [*models, chairman] if not MODEL_ID_RE.match(m)]
    if bad_ids:
        problems.append(f"Invalid model ID: {', '.join(bad_ids)}")
    stray = [m for m in data["reasoning"] if m not in models and m != chairman]
    if stray:
        problems.append(f"Reasoning set for a model not in this council: {', '.join(stray)}")
    data["perspectives"] = {m.strip(): pid for m, pid in data["perspectives"].items() if pid}
    stray_p = [m for m in data["perspectives"] if m not in models]
    if stray_p:
        problems.append(f"Perspective assigned to a model that is not a member: {', '.join(stray_p)}")
    library = {p["id"] for p in settings_store.get_perspectives()}
    unknown_p = sorted({pid for pid in data["perspectives"].values() if pid not in library})
    if unknown_p:
        problems.append("Unknown perspective: " + ", ".join(unknown_p))
    if problems:
        raise HTTPException(status_code=422, detail={"message": " ".join(problems)})

    check = await models_catalog.check_models([*models, chairman])
    if check["verified"]:
        if check["missing"]:
            raise HTTPException(status_code=422, detail={
                "message": "These models are not available on OpenRouter. Pick replacements; nothing was substituted.",
                "missing": check["missing"],
            })
        unsupported = [m for m in data["reasoning"] if models_catalog.supports_reasoning(m) is False]
        if unsupported:
            raise HTTPException(status_code=422, detail={
                "message": f"Reasoning settings are not supported by: {', '.join(unsupported)}",
            })
        data["warning"] = None
    else:
        data["warning"] = f"Saved, but model availability could not be verified ({check['error']})."
    return data


def _strip_warning(data: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in data.items() if k != "warning"}


@app.get("/api/settings")
async def get_settings():
    """All saved council configurations, the active one, and UI preferences."""
    return settings_store.load()


@app.post("/api/configs")
async def create_config(config: CouncilConfigIn):
    data = await _validate_config(config)
    saved = settings_store.create_config(_strip_warning(data))
    return {"config": saved, "warning": data["warning"]}


@app.put("/api/configs/{config_id}")
async def update_config(config_id: str, config: CouncilConfigIn):
    data = await _validate_config(config)
    saved = settings_store.update_config(config_id, _strip_warning(data))
    if saved is None:
        raise HTTPException(status_code=404, detail="Configuration not found")
    return {"config": saved, "warning": data["warning"]}


@app.delete("/api/configs/{config_id}")
async def delete_config(config_id: str):
    if not settings_store.delete_config(config_id):
        raise HTTPException(status_code=400, detail="Configuration not found, or it is the last one")
    return settings_store.load()


@app.post("/api/configs/{config_id}/activate")
async def activate_config(config_id: str):
    if not settings_store.activate_config(config_id):
        raise HTTPException(status_code=404, detail="Configuration not found")
    return settings_store.load()


@app.put("/api/settings/ui")
async def update_ui(prefs: UiPrefsIn):
    return settings_store.update_ui(prefs.model_dump(exclude_none=True))


@app.get("/api/perspectives")
async def list_perspectives():
    return settings_store.get_perspectives()


@app.post("/api/perspectives")
async def create_perspective(perspective: PerspectiveIn):
    name, text = perspective.name.strip(), perspective.instructions.strip()
    if not name or not text:
        raise HTTPException(status_code=422, detail={"message": "Name and instructions are required."})
    return settings_store.create_perspective(name, text)


@app.put("/api/perspectives/{perspective_id}")
async def update_perspective(perspective_id: str, perspective: PerspectiveIn):
    name, text = perspective.name.strip(), perspective.instructions.strip()
    if not name or not text:
        raise HTTPException(status_code=422, detail={"message": "Name and instructions are required."})
    saved = settings_store.update_perspective(perspective_id, name, text)
    if saved is None:
        raise HTTPException(status_code=404, detail="Perspective not found")
    return saved


@app.delete("/api/perspectives/{perspective_id}")
async def delete_perspective(perspective_id: str):
    affected = settings_store.delete_perspective(perspective_id)
    if affected is None:
        raise HTTPException(status_code=404, detail="Perspective not found")
    return {"settings": settings_store.load(), "unassigned_from": affected}


@app.post("/api/perspectives/restore-defaults")
async def restore_perspectives():
    settings_store.restore_default_perspectives()
    return settings_store.load()


@app.get("/api/models")
async def list_models(refresh: bool = False):
    """Live OpenRouter catalog with pricing (USD per 1M tokens) and reasoning support."""
    return await models_catalog.get_catalog(force_refresh=refresh)


@app.post("/api/models/validate")
async def validate_models(request: ValidateModelsIn):
    return await models_catalog.check_models(request.models)


async def _prepare_council(mode: str = "council", single_model: Optional[str] = None) -> Dict[str, Any]:
    """
    Load the active configuration and verify every model this mode will call.
    Returns {'config', 'reasoning', 'record', 'error', 'warning', 'members', 'perspectives'}.
    """
    config = settings_store.get_active_config()
    perspectives = settings_store.resolve_perspectives(config)
    error = warning = None
    if mode == "single":
        single_model = (single_model or config["chairman_model"]).strip()
        if not MODEL_ID_RE.match(single_model):
            return {"error": f"Invalid model ID: {single_model}", "config": config}
        members, needed = [single_model], [single_model]
    else:
        single_model = None
        members = list(config["council_models"])
        needed = members if mode == "comparison" else settings_store.all_models(config)

    check = await models_catalog.check_models(needed)
    if check["verified"] and check["missing"]:
        error = (
            "The council did not run. These models are not available on OpenRouter: "
            + ", ".join(check["missing"])
            + ". Choose replacements in Settings. No substitute models are used."
        )
    elif not check["verified"]:
        warning = f"Model availability could not be verified ({check['error']})."
    used_perspectives = {m: p for m, p in perspectives.items() if m in members}
    return {
        "config": config,
        "members": members,
        "perspectives": used_perspectives,
        "reasoning": settings_store.reasoning_params(config),
        "record": {
            "config_id": config["id"],
            "config_name": config["name"],
            "mode": mode,
            "council_models": members,
            "chairman_model": config["chairman_model"] if mode in ("council", "extended") else None,
            "reasoning": {m: e for m, e in (config.get("reasoning") or {}).items()
                          if m in members or (mode in ("council", "extended") and m == config["chairman_model"])},
            # Snapshot, so later edits to the library don't rewrite history
            "perspectives": used_perspectives,
        },
        "error": error,
        "warning": warning,
    }


def _failed_models(requested: List[str], results: List[Dict[str, Any]]) -> List[str]:
    responded = {r["model"] for r in results}
    return [m for m in requested if m not in responded]


@app.get("/api/health")
async def health():
    """
    Health check (unauthenticated, used by Render). Fails when the data disk
    can't be written, so a deploy with broken storage never goes live.
    """
    try:
        await run_in_threadpool(_probe_storage)
    except OSError:
        return JSONResponse({"status": "storage_unavailable", "service": "LLM Council API"}, status_code=503)
    return {"status": "ok", "service": "LLM Council API"}


def _probe_storage() -> None:
    folder = backup.DATA_ROOT / ".tmp"
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, prefix="health-"):
        pass


@app.get("/api/conversations", response_model=List[ConversationMetadata])
async def list_conversations(project_id: Optional[str] = None):
    """
    List conversations (metadata only). `project_id` filters to one project;
    `project_id=none` lists conversations outside any project.
    """
    conversations = storage.list_conversations()
    if project_id == "none":
        return [c for c in conversations if not c.get("project_id")]
    if project_id:
        return [c for c in conversations if c.get("project_id") == project_id]
    return conversations


def _require_project(project_id: str) -> Dict[str, Any]:
    project = projects.get_project(project_id) if projects.is_valid_id(project_id) else None
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@app.post("/api/conversations", response_model=Conversation)
async def create_conversation(request: CreateConversationRequest = None):
    """Create a new conversation, inside a project when project_id is given."""
    project_id = request.project_id if request else None
    if project_id:
        _require_project(project_id)
    conversation_id = str(uuid.uuid4())
    conversation = storage.create_conversation(conversation_id, project_id)
    return conversation


@app.get("/api/conversations/{conversation_id}", response_model=Conversation)
async def get_conversation(conversation_id: str):
    """Get a specific conversation with all its messages."""
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    costs = spending.runs_for_conversation(conversation_id)
    active = next((c for c in costs if c["status"] == "active"), None)
    return {**conversation, "costs": costs, "active_run": active}


# --- Spending-controlled council runs --------------------------------------

_jobs: set = set()  # strong references so running jobs aren't garbage-collected


def _blocked(status: int, detail: Dict[str, Any]) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _cheapest_bound(remaining: List[float]) -> Optional[float]:
    known = [r for r in remaining if r is not None]
    return min(known) if known else None


def _balance_warning(balance: Dict[str, Any], total: float) -> Optional[str]:
    available = _cheapest_bound([balance.get("credits_remaining_usd"), balance.get("key_limit_remaining_usd")])
    if available is not None and available < total:
        return (f"Your OpenRouter balance (${available:.2f}) is below this run's maximum cost (${total:.2f}). "
                "Some calls may be refused. Credits are never bought automatically.")
    return None


async def _estimate_response(council: Dict[str, Any], make_estimate, force_confirmation: bool = False) -> Dict[str, Any]:
    """Shared shape for question and round estimates. Nothing is sent or reserved."""
    limits = spending.limit_status()
    result: Dict[str, Any] = {
        "council": council.get("record"),
        "estimate": None,
        "blocked": None,
        "requires_confirmation": force_confirmation,
        "limits": limits,
        "balance": await spending.get_balance(),
        "warnings": [w for w in [council.get("warning")] if w],
    }
    if council.get("error"):
        result["blocked"] = {"code": "model_unavailable", "message": council["error"]}
        return result
    try:
        estimate = await make_estimate()
    except spending.CostBoundError as e:
        result["blocked"] = {"code": "no_cost_bound", "message": str(e)}
        return result
    result["estimate"] = estimate
    total = estimate["total_usd"]
    stored_limits = settings_store.get_spending_limits()
    problem = spending.check_limits(
        total, stored_limits, limits["day_spent_usd"], limits["month_spent_usd"], None,
        check_confirmation=False,
    )
    if problem:
        result["blocked"] = {"code": problem.code, "message": problem.message}
    result["requires_confirmation"] = bool(
        force_confirmation or stored_limits["always_confirm"] or total > stored_limits["confirm_threshold_usd"]
    )
    warning = _balance_warning(result["balance"], total)
    if warning:
        result["warnings"].append(warning)
    return result


def _question_estimator(content: str, council: Dict[str, Any], mode: str, include_title: bool,
                        context: Optional[Dict[str, Any]] = None):
    return lambda: spending.estimate_run(
        content, council["config"], include_title=include_title, mode=mode,
        single_model=council["members"][0] if mode == "single" else None,
        perspectives=council["perspectives"], project_text=(context or {}).get("text"),
    )


def _project_context(conversation: Dict[str, Any], question: str,
                     exclude_conversation: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Instructions and retrieved material for a question in a project conversation,
    computed once and used for both the estimate and the run. None outside a project.
    """
    project_id = conversation.get("project_id")
    project = projects.get_project(project_id) if project_id else None
    if project is None:
        return None
    try:
        built = knowledge.build_context(project, question, exclude_conversation)
    except Exception as e:  # retrieval is best-effort; instructions still apply
        print(f"Retrieval failed for project {project_id}: {e}")
        built = knowledge.build_context({**project, "retrieval": {"enabled": False}}, question)
        built["retrieval_error"] = "Project search was unavailable; only the project instructions were included."
    return {"project_id": project_id, "project_name": project["name"], **built}


def _context_record(context: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What is stored with an answer and shown to the owner: which project material the models saw."""
    if not context:
        return None
    return {k: context.get(k) for k in ("project_id", "project_name", "instructions", "sources", "retrieval_error")}


def _reindex(conversation_id: str) -> None:
    try:
        knowledge.index_conversation(conversation_id)
    except Exception as e:
        print(f"Could not index conversation {conversation_id}: {e}")


@app.post("/api/conversations/{conversation_id}/estimate")
async def estimate_message(conversation_id: str, request: EstimateRequest):
    """
    Preview what a question would cost in the chosen mode. Nothing is sent or
    reserved. Returns the itemised upper-bound estimate, limit status,
    OpenRouter balance, whether confirmation is needed, and any blocking rule.
    """
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    council = await _prepare_council(request.mode, request.single_model)
    context = _project_context(conversation, request.content)
    result = await _estimate_response(
        council, _question_estimator(request.content, council, request.mode, len(conversation["messages"]) == 0, context)
    )
    result["context"] = _context_record(context)
    return result


def _launch(run_id: str, coro) -> Dict[str, Any]:
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(coro(queue.put_nowait))
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)
    return {"run_id": run_id, "queue": queue, "task": task}


async def _start_run(conversation_id: str, request: SendMessageRequest) -> Dict[str, Any]:
    """
    Validate, estimate and reserve; then start the run as a background job.
    Raises HTTPException with a structured detail if any rule blocks the run.
    """
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    is_first_message = len(conversation["messages"]) == 0

    council = await _prepare_council(request.mode, request.single_model)
    if council["error"]:
        raise _blocked(409, {"code": "model_unavailable", "message": council["error"]})
    context = _project_context(conversation, request.content)
    try:
        estimate = await _question_estimator(request.content, council, request.mode, is_first_message, context)()
    except spending.CostBoundError as e:
        raise _blocked(503, {"code": "no_cost_bound", "message": str(e)})
    try:
        run_id = spending.reserve(
            conversation_id, request.idempotency_key, estimate, request.approved_max_usd,
            council["config"]["name"], kind=request.mode,
        )
    except spending.SpendingBlocked as e:
        raise _blocked(e.status, e.detail())

    # Reserved: from here on the run proceeds even if the client disconnects
    storage.add_user_message(conversation_id, request.content)
    _reindex(conversation_id)
    return _launch(run_id, lambda emit: _run_council_job(
        run_id, conversation_id, request.content, council, estimate, emit, context
    ))


async def _tracked(run_id: str, reserved: float, reasoning: Dict[str, str], emit, body,
                   project_text: Optional[str] = None) -> Dict[str, Any]:
    """
    Run `body(tracker)` under a spending tracker, then settle the run and emit
    its cost. Every paid call inside goes through the tracker; none is retried.
    Project text (if any) is added to every paid call except the title.
    """
    tracker = spending.RunTracker(run_id, reserved, reasoning)
    current_run.set(tracker)  # task-local; inherited by tasks created below
    current_project_text.set(project_text)
    status, error = "completed", None
    result: Dict[str, Any] = {}
    try:
        result = await body(tracker) or {}
    except asyncio.CancelledError:
        status, error = "interrupted", "cancelled"
        raise
    except Exception as e:
        status, error = "failed", f"{type(e).__name__}: {e}"
        print(f"Run {run_id} failed: {error}")
        emit({"type": "error", "message": "The run failed. Spending so far has been recorded."})
    finally:
        spending.finish_run(run_id, status, error)
        cost = spending.get_run(run_id)
        result.setdefault("metadata", {})["cost"] = cost
        emit({"type": "cost", "data": cost, "skipped_calls": tracker.refused})
        if status == "completed":
            emit({"type": "complete"})
        emit(None)
    return result


async def _run_council_job(run_id, conversation_id, content, council, estimate, emit, context=None) -> Dict[str, Any]:
    """Run the chosen mode. Stage 1 answers are always independent and in parallel."""
    config = council["config"]
    mode = council["record"]["mode"]
    models = council["members"]
    reasoning = council["reasoning"]
    record = {**council["record"], "run_id": run_id}

    async def body(tracker):
        emit({
            "type": "council", "data": council["record"], "warning": council["warning"],
            "run_id": run_id, "mode": mode, "context": _context_record(context),
            "estimate": {"total_usd": estimate["total_usd"], "by_model": estimate["by_model"]},
        })

        title_task = None
        if estimate["title_enabled"]:
            title_task = asyncio.create_task(generate_conversation_title(content))

        # Stage 1: independent answers
        emit({"type": "stage1_start"})
        stage1_results = await stage1_collect_responses(content, models, reasoning, council["perspectives"])
        failed = _failed_models(models, stage1_results)
        emit({"type": "stage1_complete", "data": stage1_results, "failed_models": failed})

        stage2_results, stage3_result, metadata = [], None, {}
        if mode in ("council", "extended"):
            if not stage1_results:
                # No answers, no ranking or synthesis
                stage3_result = {"model": "error", "response": "All models failed to respond. Please try again.",
                                 "error": True, "missing_sections": []}
                emit({"type": "stage3_complete", "data": stage3_result})
            else:
                # Stage 2: anonymous peer evaluation
                emit({"type": "stage2_start"})
                stage2_results, label_to_model = await stage2_collect_rankings(content, stage1_results, models, reasoning)
                metadata = {
                    "label_to_model": label_to_model,
                    "aggregate_rankings": calculate_aggregate_rankings(stage2_results, label_to_model),
                    "dissent": dissent_record(stage1_results, stage2_results, label_to_model),
                }
                emit({"type": "stage2_complete", "data": stage2_results, "metadata": metadata,
                      "failed_models": _failed_models(models, stage2_results)})

                # Stage 3: structured chairman synthesis
                emit({"type": "stage3_start"})
                stage3_result = await stage3_synthesize_final(
                    content, stage1_results, stage2_results, config["chairman_model"], reasoning
                )
                emit({"type": "stage3_complete", "data": stage3_result})
        elif not stage1_results:
            emit({"type": "error", "message": "No model responded. Nothing else was sent."})

        if title_task:
            title = await title_task
            storage.update_conversation_title(conversation_id, title)
            emit({"type": "title_complete", "data": {"title": title}})

        extra = {"context": _context_record(context)} if context else {}
        storage.add_assistant_message(
            conversation_id, stage1_results, stage2_results, stage3_result, record,
            mode=mode, metadata=metadata, failed_models=failed, **extra,
        )
        _reindex(conversation_id)
        return {
            "stage1": stage1_results, "stage2": stage2_results, "stage3": stage3_result,
            "metadata": {
                **metadata, "mode": mode, "council": council["record"], "failed_models": failed,
                "skipped_calls": tracker.refused, "warning": council["warning"], "run_id": run_id,
                "context": _context_record(context),
            },
        }

    return await _tracked(run_id, estimate["total_usd"], config.get("reasoning") or {}, emit, body,
                          (context or {}).get("text"))


@app.post("/api/conversations/{conversation_id}/message")
async def send_message(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and run the chosen mode.
    Returns the complete response with all stages and its cost.
    """
    started = await _start_run(conversation_id, request)
    # Shielded: a dropped client doesn't cancel calls that are already paid for
    return await asyncio.shield(started["task"])


def _sse(queue: asyncio.Queue) -> StreamingResponse:
    async def event_generator():
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # Stop reverse proxies from buffering the stream
            "X-Accel-Buffering": "no",
        }
    )


@app.post("/api/conversations/{conversation_id}/message/stream")
async def send_message_stream(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and stream the run as Server-Sent Events. If the client
    disconnects, the run continues and is saved to the conversation.
    """
    started = await _start_run(conversation_id, request)
    return _sse(started["queue"])


# --- Extended council rounds -------------------------------------------------

async def _round_context(conversation_id: str, kind: str) -> Dict[str, Any]:
    """The latest assistant message, checked as eligible for another round."""
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    messages = conversation["messages"]
    index = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "assistant"), None)
    if index is None or index == 0:
        raise _blocked(409, {"code": "round_unavailable", "message": "There is no council answer to deliberate on."})
    message = messages[index]
    question = messages[index - 1].get("content", "")
    record = message.get("council") or {}
    rounds = message.get("rounds") or []
    stage3 = message.get("stage3") or {}
    if message.get("mode") != "extended":
        raise _blocked(409, {"code": "round_unavailable",
                             "message": "Rebuttal and reconsideration rounds are only available in Extended council mode."})
    if not message.get("stage1") or not stage3 or stage3.get("error"):
        raise _blocked(409, {"code": "round_unavailable",
                             "message": "The council did not complete, so there is nothing to deliberate on."})
    if len(rounds) >= MAX_ROUNDS:
        raise _blocked(409, {"code": "round_limit", "message": f"This answer already has the maximum of {MAX_ROUNDS} rounds."})

    members = [r["model"] for r in message["stage1"]]
    chairman = record.get("chairman_model") or stage3.get("model")
    check = await models_catalog.check_models(list(dict.fromkeys([*members, chairman])))
    error = warning = None
    if check["verified"] and check["missing"]:
        error = ("The round did not run. These models are no longer available on OpenRouter: "
                 + ", ".join(check["missing"]) + ". No substitute models are used.")
    elif not check["verified"]:
        warning = f"Model availability could not be verified ({check['error']})."
    effort = record.get("reasoning") or {}
    previous = rounds[-1]["synthesis"]["response"] if rounds else stage3.get("response", "")
    # This conversation's own deliberation is already in the round prompts
    context = _project_context(conversation, question, exclude_conversation=conversation_id)
    return {
        "context": context,
        "index": index, "question": question, "message": message, "rounds": rounds,
        "chairman": chairman, "effort": effort,
        "reasoning": {m: {"effort": e} for m, e in effort.items() if e in settings_store.REASONING_EFFORTS},
        "previous": previous, "record": {**record, "round_kind": kind, "round_number": len(rounds) + 1},
        "error": error, "warning": warning,
    }


def _round_estimator(ctx: Dict[str, Any], kind: str):
    return lambda: spending.estimate_round(
        kind, ctx["question"], ctx["message"]["stage1"], ctx["message"].get("stage2") or [],
        ctx["rounds"], ctx["previous"], ctx["chairman"], ctx["effort"],
        project_text=(ctx.get("context") or {}).get("text"),
    )


@app.post("/api/conversations/{conversation_id}/rounds/estimate")
async def estimate_round(conversation_id: str, request: RoundRequest):
    """Cost of one more rebuttal or reconsideration round. Always needs confirmation."""
    ctx = await _round_context(conversation_id, request.kind)
    result = await _estimate_response(ctx, _round_estimator(ctx, request.kind), force_confirmation=True)
    result["context"] = _context_record(ctx["context"])
    return result


@app.post("/api/conversations/{conversation_id}/rounds/stream")
async def run_round_stream(conversation_id: str, request: RunRoundRequest):
    """
    Run one approved round. Every member who answered in stage 1 responds,
    then the chairman updates the synthesis. Earlier stages are preserved.
    """
    ctx = await _round_context(conversation_id, request.kind)
    if ctx["error"]:
        raise _blocked(409, {"code": "model_unavailable", "message": ctx["error"]})
    try:
        estimate = await _round_estimator(ctx, request.kind)()
    except spending.CostBoundError as e:
        raise _blocked(503, {"code": "no_cost_bound", "message": str(e)})
    try:
        run_id = spending.reserve(
            conversation_id, request.idempotency_key, estimate, request.approved_max_usd,
            ctx["record"].get("config_name") or "Extended council", kind=request.kind, force_confirmation=True,
        )
    except spending.SpendingBlocked as e:
        raise _blocked(e.status, e.detail())

    async def job(emit):
        async def body(tracker):
            emit({"type": "round_start", "kind": request.kind, "run_id": run_id,
                  "round_number": len(ctx["rounds"]) + 1, "warning": ctx["warning"],
                  "context": _context_record(ctx["context"]),
                  "estimate": {"total_usd": estimate["total_usd"], "by_model": estimate["by_model"]}})
            msg = ctx["message"]
            result = await run_round(
                request.kind, ctx["question"], msg["stage1"], msg.get("stage2") or [], ctx["rounds"],
                ctx["previous"], ctx["chairman"], ctx["reasoning"],
                on_members_done=lambda r: emit({"type": "round_responses", "data": r}),
            )
            result.update(run_id=run_id, number=len(ctx["rounds"]) + 1)
            if ctx["context"]:
                result["context"] = _context_record(ctx["context"])
            storage.append_round(conversation_id, ctx["index"], result)
            _reindex(conversation_id)
            emit({"type": "round_complete", "data": result})
            return {"round": result}

        return await _tracked(run_id, estimate["total_usd"], ctx["effort"], emit, body,
                              (ctx["context"] or {}).get("text"))

    return _sse(_launch(run_id, job)["queue"])


# --- Project workspaces -------------------------------------------------------

class ProjectIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=projects.MAX_INSTRUCTIONS)


class RetrievalIn(BaseModel):
    enabled: Optional[bool] = None
    max_context_chars: Optional[int] = Field(default=None, ge=1000, le=60_000)


class ProjectPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=2000)
    instructions: Optional[str] = Field(default=None, max_length=projects.MAX_INSTRUCTIONS)
    retrieval: Optional[RetrievalIn] = None


class OwnerEntryIn(BaseModel):
    kind: Literal["decision", "hypothesis", "rejected", "question"]
    text: str = Field(..., min_length=1, max_length=20_000)
    note: str = Field(default="", max_length=4000)
    # The entry this responds to, e.g. the AI recommendation being decided or rejected
    based_on: Optional[str] = None
    # Required for decisions: the owner explicitly confirms this is their decision
    owner_confirmed: bool = False


class AiEntryIn(BaseModel):
    """A verbatim quote from a stored AI output, saved as a recommendation, hypothesis or question."""
    kind: Literal["recommendation", "hypothesis", "question"]
    conversation_id: str
    message_index: int = Field(..., ge=0)
    part: Dict[str, Any]
    quote: str = Field(..., min_length=1, max_length=20_000)
    note: str = Field(default="", max_length=4000)


class EntryPatch(BaseModel):
    text: Optional[str] = Field(default=None, min_length=1, max_length=20_000)
    note: Optional[str] = Field(default=None, max_length=4000)


class ConversationPatch(BaseModel):
    project_id: Optional[str] = None


def _project_error(e: projects.ProjectError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(e))


def _project_summary(project: Dict[str, Any], conversations: List[Dict[str, Any]]) -> Dict[str, Any]:
    pid = project["id"]
    return {
        **{k: project.get(k) for k in ("id", "name", "description", "created_at", "updated_at")},
        "document_count": len(projects.list_documents(pid)),
        "entry_count": len(projects.list_entries(pid)),
        "conversation_count": sum(1 for c in conversations if c.get("project_id") == pid),
        "has_instructions": bool((project.get("instructions") or "").strip()),
    }


def _reindex_entries(project_id: str) -> None:
    try:
        knowledge.index_entries(project_id)
    except Exception as e:
        print(f"Could not index entries of project {project_id}: {e}")


@app.get("/api/projects")
async def list_projects():
    conversations = storage.list_conversations()
    return [_project_summary(p, conversations) for p in projects.list_projects()]


@app.post("/api/projects")
async def create_project(body: ProjectIn):
    return projects.create_project(body.name.strip(), body.description.strip(), body.instructions)


@app.get("/api/projects/{project_id}")
async def get_project(project_id: str):
    project = _require_project(project_id)
    return {
        **project,
        "documents": projects.list_documents(project_id),
        "entries": projects.list_entries(project_id),
        "entry_kinds": projects.ENTRY_KINDS,
        "conversations": [c for c in storage.list_conversations() if c.get("project_id") == project_id],
    }


@app.patch("/api/projects/{project_id}")
async def update_project(project_id: str, body: ProjectPatch):
    _require_project(project_id)
    changes = body.model_dump(exclude_none=True)
    if "name" in changes:
        changes["name"] = changes["name"].strip()
    if "retrieval" in changes:
        changes["retrieval"] = {k: v for k, v in changes["retrieval"].items() if v is not None}
    try:
        return projects.update_project(project_id, changes)
    except projects.ProjectError as e:
        raise _project_error(e)


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    _require_project(project_id)
    if any(c.get("project_id") == project_id for c in storage.list_conversations()):
        raise HTTPException(status_code=409, detail="Move or export this project's conversations first.")
    try:
        projects.delete_project(project_id)
    except projects.ProjectError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"deleted": project_id}


def _parse_client_date(value: Optional[str]) -> Optional[str]:
    """The file's own modification time as reported by the browser (ms since epoch or ISO)."""
    if not value:
        return None
    from datetime import datetime, timezone
    try:
        if value.isdigit():
            return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat(timespec="seconds")
        return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


@app.post("/api/projects/{project_id}/documents")
async def upload_document(
    project_id: str,
    file: UploadFile = File(...),
    last_modified: Optional[str] = Form(default=None),
    note: str = Form(default="", max_length=2000),
):
    """
    Import a Markdown, text or JSON file. The bytes are streamed to the data
    disk unchanged (memory use doesn't grow with file size); same name = new version.
    """
    _require_project(project_id)
    try:
        result = await run_in_threadpool(
            projects.import_document, project_id, file.filename or "", file.file,
            _parse_client_date(last_modified), note.strip(), file.size,
        )
    except projects.StorageFull as e:
        raise HTTPException(status_code=507, detail=str(e))
    except projects.ProjectError as e:
        raise _project_error(e)
    finally:
        await file.close()
    if result["status"] != "unchanged":
        try:
            await run_in_threadpool(knowledge.index_document, project_id, result["document"]["id"])
        except Exception as e:
            print(f"Could not index document: {e}")
            result["warning"] = "Stored, but it could not be added to search yet. It will be indexed on the next restart."
    return result


def _require_document(project_id: str, document_id: str) -> Dict[str, Any]:
    _require_project(project_id)
    meta = projects.get_document(project_id, document_id) if projects.is_valid_id(document_id) else None
    if meta is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return meta


@app.get("/api/projects/{project_id}/documents")
async def list_documents(project_id: str):
    _require_project(project_id)
    return projects.list_documents(project_id)


@app.get("/api/projects/{project_id}/documents/{document_id}")
async def get_document(
    project_id: str, document_id: str, version: Optional[int] = None,
    start_line: int = Query(default=1, ge=1), max_lines: int = Query(default=2000, ge=1, le=20000),
):
    """A document version's metadata and the exact text of a window of its lines."""
    meta = _require_document(project_id, document_id)
    window = await run_in_threadpool(projects.read_lines, project_id, document_id, version, start_line, max_lines)
    if window is None:
        raise HTTPException(status_code=404, detail="Version not found")
    number = version or meta["versions"][-1]["version"]
    total = next((v.get("lines") for v in meta["versions"] if v["version"] == number), None)
    return {"document": meta, "version": number, "total_lines": total, **window}


@app.get("/api/projects/{project_id}/documents/{document_id}/download")
async def download_document(project_id: str, document_id: str, version: Optional[int] = None):
    """The original uploaded bytes of a version, as a file download."""
    meta = _require_document(project_id, document_id)
    path = projects.version_path(project_id, document_id, version)
    if path is None:
        raise HTTPException(status_code=404, detail="Version not found")
    number = version or meta["versions"][-1]["version"]
    name = meta["filename"]
    if number != meta["versions"][-1]["version"]:
        stem, dot, ext = name.rpartition(".")
        name = f"{stem}.v{number}.{ext}" if dot else f"{name}.v{number}"
    media = {"json": "application/json", "markdown": "text/markdown", "text": "text/plain"}[meta["kind"]]
    # Streamed from disk, byte for byte
    return FileResponse(path, media_type=f"{media}; charset=utf-8", headers=_attachment(name))


def _attachment(filename: str) -> Dict[str, str]:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", filename) or "download"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"}


@app.delete("/api/projects/{project_id}/documents/{document_id}")
async def delete_document(project_id: str, document_id: str):
    _require_document(project_id, document_id)
    projects.delete_document(project_id, document_id)
    try:
        knowledge.remove_document(document_id)
    except Exception as e:
        print(f"Could not unindex document: {e}")
    return {"deleted": document_id}


@app.get("/api/projects/{project_id}/entries")
async def list_entries(project_id: str):
    _require_project(project_id)
    return projects.list_entries(project_id)


@app.post("/api/projects/{project_id}/entries")
async def add_owner_entry(project_id: str, body: OwnerEntryIn):
    """An entry written by the owner. Decisions require explicit confirmation."""
    _require_project(project_id)
    entry = {"kind": body.kind, "author": "owner", "text": body.text, "note": body.note.strip()}
    if body.based_on:
        entry["based_on"] = body.based_on
    if body.kind == "decision":
        entry["owner_confirmed"] = body.owner_confirmed
    try:
        created = projects.add_entry(project_id, entry)
    except projects.ProjectError as e:
        raise _project_error(e)
    _reindex_entries(project_id)
    return created


@app.post("/api/projects/{project_id}/entries/from-ai")
async def add_ai_entry(project_id: str, body: AiEntryIn):
    """
    Save part of a stored AI output to the project. The quote must appear in
    that output exactly; it is attributed to its model and never becomes a decision.
    """
    project = _require_project(project_id)
    conversation = storage.get_conversation(body.conversation_id) if storage.is_valid_conversation_id(body.conversation_id) else None
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conversation.get("project_id") != project_id:
        raise HTTPException(status_code=422, detail="That conversation is not part of this project.")
    messages = conversation["messages"]
    if body.message_index >= len(messages) or messages[body.message_index].get("role") != "assistant":
        raise HTTPException(status_code=404, detail="Message not found")
    part = projects.message_part_text(messages[body.message_index], body.part)
    if part is None:
        raise HTTPException(status_code=404, detail="That part of the answer was not found")
    quote_text = body.quote.strip()
    if quote_text not in part["text"] and projects.normalize_ws(quote_text) not in projects.normalize_ws(part["text"]):
        raise HTTPException(status_code=422, detail="The quote must be copied exactly from the AI output.")
    entry = {
        "kind": body.kind, "author": "ai", "text": quote_text, "note": body.note.strip(),
        "source": {
            "conversation_id": body.conversation_id, "conversation_title": conversation.get("title"),
            "message_index": body.message_index, "part": body.part, "model": part["model"], "label": part["label"],
        },
    }
    try:
        created = projects.add_entry(project["id"], entry)
    except projects.ProjectError as e:
        raise _project_error(e)
    _reindex_entries(project_id)
    return created


@app.patch("/api/projects/{project_id}/entries/{entry_id}")
async def update_entry(project_id: str, entry_id: str, body: EntryPatch):
    _require_project(project_id)
    try:
        updated = projects.update_entry(project_id, entry_id, body.model_dump(exclude_none=True))
    except projects.ProjectError as e:
        raise _project_error(e)
    if updated is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    _reindex_entries(project_id)
    return updated


@app.delete("/api/projects/{project_id}/entries/{entry_id}")
async def delete_entry(project_id: str, entry_id: str):
    _require_project(project_id)
    try:
        deleted = projects.delete_entry(project_id, entry_id)
    except projects.ProjectError as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=404, detail="Entry not found")
    _reindex_entries(project_id)
    return {"deleted": entry_id}


@app.get("/api/projects/{project_id}/search")
async def search_project(
    project_id: str,
    q: str = Query(..., min_length=1, max_length=500),
    types: Optional[str] = Query(default=None, pattern=r"^(document|entry|conversation)(,(document|entry|conversation))*$"),
):
    """Local full-text search over this project's documents, knowledge entries and conversations."""
    _require_project(project_id)
    results = knowledge.search(project_id, q, limit=30, source_types=types.split(",") if types else None)
    return [{**r, "reference": knowledge.reference(r)} for r in results]


def _spool_file(prefix: str, suffix: str):
    """A temporary file on the data disk (not the small container filesystem)."""
    folder = os.path.join(str(backup.DATA_ROOT), ".tmp")
    os.makedirs(folder, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=folder, prefix=prefix, suffix=suffix)
    return os.fdopen(fd, "w", encoding="utf-8", newline=""), path


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


@app.get("/api/projects/{project_id}/export")
async def export_project(project_id: str, format: Literal["json", "markdown"] = "json"):
    """Write the export to a temporary file (memory stays flat for large archives), then send it."""
    project = _require_project(project_id)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", project["name"]).strip("-").lower() or "project"

    def build():
        out, path = _spool_file("export-", ".md" if format == "markdown" else ".json")
        try:
            with out:
                if format == "markdown":
                    export.write_project_markdown(project_id, out)
                else:
                    export.write_project_json(project_id, out, spending.runs_for_conversation)
            return path
        except BaseException:
            _remove(path)
            raise

    path = await run_in_threadpool(build)
    media = "text/markdown; charset=utf-8" if format == "markdown" else "application/json"
    return FileResponse(path, media_type=media, headers=_attachment(f"{slug}.{'md' if format == 'markdown' else 'json'}"),
                        background=BackgroundTask(_remove, path))


# --- Backups ------------------------------------------------------------------

def _backup_error(e: Exception) -> HTTPException:
    return HTTPException(status_code=507 if "space" in str(e) else 422, detail=str(e))


@app.get("/api/backups")
async def get_backups():
    """Snapshots on the disk, what happened at the last start, and any queued restore."""
    return {
        "snapshots": backup.list_snapshots(),
        "keep": backup.BACKUP_KEEP,
        "startup": STARTUP_STATUS,
        "pending_restore": backup.pending_restore(),
        "persistent_disk": os.path.ismount(str(backup.DATA_ROOT)),
        "app_version": backup.APP_VERSION,
    }


@app.post("/api/backups/snapshot")
async def create_backup_snapshot():
    try:
        return await run_in_threadpool(backup.create_snapshot, "manual")
    except backup.BackupError as e:
        raise _backup_error(e)


@app.get("/api/backups/download")
async def download_backup():
    """A complete zip of all stored data with a SHA-256 manifest, to keep somewhere else."""
    try:
        path = await run_in_threadpool(backup.build_archive, backup.DATA_ROOT / ".tmp")
    except backup.BackupError as e:
        raise _backup_error(e)
    name = f"llm-council-backup-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.zip"
    return FileResponse(str(path), media_type="application/zip", headers=_attachment(name),
                        background=BackgroundTask(_remove, str(path)))


class RestoreSnapshotRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


@app.post("/api/backups/restore")
async def queue_restore_snapshot(body: RestoreSnapshotRequest):
    """Queue a snapshot restore for the next restart (current data is moved aside, not deleted)."""
    try:
        return backup.stage_restore("snapshot", name=body.name)
    except backup.BackupError as e:
        raise _backup_error(e)


@app.post("/api/backups/restore-upload")
async def queue_restore_archive(file: UploadFile = File(...)):
    """Verify an uploaded backup zip now; restore it at the next restart."""
    def receive():
        folder = backup.DATA_ROOT / ".tmp"
        folder.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=folder, prefix="restore-", suffix=".zip")
        written = 0
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > backup.MAX_RESTORE_BYTES:
                    out.close()
                    _remove(path)
                    raise backup.BackupError("The archive is larger than the restore limit (MAX_RESTORE_BYTES).")
                out.write(chunk)
        try:
            return backup.stage_restore("archive", upload=Path(path))
        finally:
            _remove(path)  # moved into place on success; removed on failure

    try:
        return await run_in_threadpool(receive)
    except backup.BackupError as e:
        raise _backup_error(e)
    finally:
        await file.close()


@app.delete("/api/backups/restore")
async def cancel_restore():
    return {"cancelled": backup.cancel_restore()}


@app.patch("/api/conversations/{conversation_id}")
async def update_conversation(conversation_id: str, body: ConversationPatch):
    """Move a conversation into a project, or out of one (project_id null)."""
    if storage.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if body.project_id:
        _require_project(body.project_id)
    storage.set_conversation_project(conversation_id, body.project_id)
    _reindex(conversation_id)
    conversation = storage.get_conversation(conversation_id)
    return {k: conversation.get(k) for k in ("id", "title", "project_id")}


@app.get("/api/conversations/{conversation_id}/export")
async def export_conversation(conversation_id: str, format: Literal["json", "markdown"] = "markdown"):
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    costs = spending.runs_for_conversation(conversation_id)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", conversation.get("title") or "conversation").strip("-").lower() or "conversation"
    if format == "markdown":
        return Response(export.conversation_markdown(conversation, costs), media_type="text/markdown; charset=utf-8",
                        headers=_attachment(f"{slug}.md"))
    return Response(json.dumps(export.conversation_json(conversation, costs), indent=2, ensure_ascii=False),
                    media_type="application/json", headers=_attachment(f"{slug}.json"))


# --- Spending dashboard -----------------------------------------------------

@app.get("/api/spending")
async def get_spending(period: Literal["day", "week", "month", "lifetime"] = "month"):
    """Totals by period, limits, breakdowns by model/stage/conversation, balance."""
    titles = {c["id"]: c["title"] for c in storage.list_conversations()}
    data = spending.summary(titles, breakdown_period=period)
    data["balance"] = await spending.get_balance()
    return data


@app.get("/api/spending/balance")
async def get_balance(refresh: bool = False):
    return await spending.get_balance(force=refresh)


@app.put("/api/spending/limits")
async def update_spending_limits(limits: SpendingLimitsIn):
    data = limits.model_dump(exclude_none=True)
    if "timezone" in data:
        try:
            ZoneInfo(data["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(status_code=422, detail={"message": f"Unknown time zone: {data['timezone']}"})
    return settings_store.update_spending_limits(data)


# --- Built frontend (production) ------------------------------------------
# Registered last so the API routes above always take precedence.
if os.path.isdir(FRONTEND_DIST):
    _assets_dir = os.path.join(FRONTEND_DIST, "assets")
    if os.path.isdir(_assets_dir):
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

    _dist_root = os.path.realpath(FRONTEND_DIST)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(full_path: str):
        """Serve a file from the build if it exists, else the SPA's index.html."""
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = os.path.realpath(os.path.join(_dist_root, full_path))
        if full_path and candidate.startswith(_dist_root + os.sep) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(os.path.join(_dist_root, "index.html"), headers={"Cache-Control": "no-cache"})
else:
    @app.get("/", include_in_schema=False)
    async def root():
        return {"status": "ok", "service": "LLM Council API", "frontend": "not built"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8001")))
