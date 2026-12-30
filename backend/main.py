"""FastAPI backend for LLM Council."""

from fastapi import FastAPI, HTTPException, Request, Form, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, HTMLResponse, RedirectResponse, JSONResponse, FileResponse, Response
from urllib.parse import quote
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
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

from . import storage, auth, settings_store, models_catalog, spending, projects, knowledge, export, config, backup, runs, \
    agents, checkpoints, chief_of_staff, intelligence, mcp_server, oauth, research, resources, sources_api
from .config import CORS_ORIGINS, FRONTEND_DIST, MAX_COUNCIL_SIZE
from .planning import MODEL_ID_RE, Approach, Depth, Effort, EstimateRequest, Profile, Resources, RoundRequest, RunRoundRequest, SendMessageRequest

@asynccontextmanager
async def lifespan(_app):
    # Before anything opens the data: refuse to run without the persistent
    # disk (when required), apply a restore the owner queued, and snapshot
    # the data before a new app version first touches it.
    global STARTUP_STATUS
    STARTUP_STATUS = backup.startup_checks()
    projects.clean_incoming()
    # Runs that were in progress when the server stopped can be finished by the
    # owner (checkpoints.py); their in-flight calls stay counted at their upper bound.
    checkpoints.prune()
    recovered = spending.recover_interrupted()
    if recovered:
        print(f"Marked {recovered} interrupted council run(s) after restart")
    # The search index is derived data: (re)built from the stored files if missing
    knowledge.ensure_ready()
    yield


STARTUP_STATUS: Dict[str, Any] = {}

app = FastAPI(title="LLM Council API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

# Paths reachable without logging in
PUBLIC_PATHS = {"/login", "/api/health", "/favicon.ico", "/vite.svg",
                *oauth.PUBLIC_PATHS,
                "/mcp"}  # external assistants: checks its own access tokens (mcp_server.py)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
UPLOAD_PATH_RE = re.compile(r"^/api/projects/[^/]+/documents/?$")
UPLOAD_OVERHEAD_BYTES = 64 * 1024  # multipart framing and the form's other fields


@app.exception_handler(knowledge.IndexBuilding)
async def index_building(_request: Request, e: knowledge.IndexBuilding):
    return JSONResponse({"detail": str(e)}, status_code=503)


CONSENT_PATH = "/oauth/authorize"  # the only page a login returns to


def _after_login(target: Optional[str]) -> str:
    return target if target and target.startswith(CONSENT_PATH + "?") and "\\" not in target else "/"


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


# Answers are written by models that also read untrusted text. Without this, an
# answer could contain an image whose address carries private text to another
# site the moment it is shown. Links still work, but only when tapped.
CONTENT_POLICY = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; "
                  "frame-ancestors 'none'")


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
            back = f"?next={quote(path + '?' + request.url.query, safe='')}" if path == CONSENT_PATH else ""
            return RedirectResponse(f"/login{back}", status_code=303)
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
    response.headers.setdefault("Content-Security-Policy", CONTENT_POLICY)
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
  {target}
  <h1>LLM Council</h1>
  {error}
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">Sign in</button>
</form>
</body>
</html>"""


def _login_page(error: str = "", status_code: int = 200, target: str = "/") -> HTMLResponse:
    error_html = f'<p class="error">{escape(error)}</p>' if error else ""
    return HTMLResponse(LOGIN_PAGE.format(
        error=error_html, target=f'<input type="hidden" name="next" value="{escape(target, quote=True)}">' if target != "/" else ""), status_code=status_code)


@app.get("/login")
async def login_form(request: Request, next: Optional[str] = None):
    if auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME)):
        return RedirectResponse(_after_login(next), status_code=303)
    if not auth.auth_configured():
        return _login_page("Sign-in is disabled: COUNCIL_PASSWORD is not set on the server.", 503)
    return _login_page(target=_after_login(next))


@app.post("/login")
async def login(request: Request, password: str = Form(...), next: Optional[str] = Form(default=None)):
    ip = auth.client_ip(request.headers, request.client.host if request.client else None)
    if not auth.auth_configured():
        return _login_page("Sign-in is disabled: COUNCIL_PASSWORD is not set on the server.", 503)
    if auth.is_locked_out(ip):
        return _login_page("Too many failed attempts. Try again in 15 minutes.", 429)
    if not auth.check_password(password):
        auth.record_failure(ip)
        return _login_page("Incorrect password.", 401, _after_login(next))

    auth.clear_failures(ip)
    response = RedirectResponse(_after_login(next), status_code=303)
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


class Strict(BaseModel):
    """Settings and limits: a misspelled or outdated field is refused, not silently ignored."""
    model_config = ConfigDict(extra="forbid")


class CreateConversationRequest(BaseModel):
    """Request to create a new conversation, optionally inside a project."""
    project_id: Optional[str] = None


class PerspectiveIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    instructions: str = Field(..., min_length=1, max_length=4000)


class SpendingLimitsIn(Strict):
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
    research_max_tokens: Optional[int] = Field(default=None, ge=1024, le=64_000)
    # Answers may run past the planned length while there is approved money left, instead of being cut off
    flexible_output: Optional[bool] = None
    research_daily_limit_usd: Optional[float] = Field(default=None, ge=0, le=10_000)
    # What each resource profile may use on one assignment
    resource_economy_usd: Optional[float] = Field(default=None, gt=0, le=1_000)
    resource_balanced_usd: Optional[float] = Field(default=None, gt=0, le=1_000)
    resource_deep_usd: Optional[float] = Field(default=None, gt=0, le=1_000)
    resource_exceptional_usd: Optional[float] = Field(default=None, gt=0, le=1_000)
    # Whether the owner may approve single assignments above the limits
    exceptions_enabled: Optional[bool] = None
    # Allowance for all external assistants together; 0 = no paid consultations. No daily part = only the other two apply
    autonomous_per_assignment_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    autonomous_daily_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    autonomous_monthly_usd: Optional[float] = Field(default=None, ge=0, le=10_000)


class ConversationMetadata(BaseModel):
    """Conversation metadata for list view."""
    id: str
    created_at: str
    title: str
    message_count: int
    project_id: Optional[str] = None
    consultation: Optional[Dict[str, Any]] = None  # set when an external assistant asked


class Conversation(BaseModel):
    """Full conversation with all messages."""
    id: str
    created_at: str
    title: str
    messages: List[Dict[str, Any]]
    project_id: Optional[str] = None
    consultation: Optional[Dict[str, Any]] = None
    costs: List[Dict[str, Any]] = Field(default_factory=list)
    active_run: Optional[Dict[str, Any]] = None
    interrupted: Optional[Dict[str, Any]] = None  # a run that was cut off and can be finished


# --- Council configuration & model catalog ---------------------------------

class CouncilConfigIn(BaseModel):
    """A named council configuration as submitted by the settings screen."""
    name: str = Field(..., min_length=1, max_length=60)
    council_models: List[str] = Field(..., min_length=1, max_length=MAX_COUNCIL_SIZE)
    chairman_model: str = Field(..., min_length=1, max_length=200)
    # Effort per member; the key "chairman" sets the chairman's own synthesis effort
    reasoning: Dict[str, Effort] = Field(default_factory=dict)
    # Intelligence profile for members without their own effort
    profile: Optional[Profile] = None
    # Member model ID -> perspective ID from the perspective library
    perspectives: Dict[str, str] = Field(default_factory=dict)


class UiPrefsIn(Strict):
    theme: Optional[Literal["system", "light", "dark"]] = None
    expand_stages: Optional[Literal["final_only", "all"]] = None
    default_mode: Optional[Literal[
        "auto", "single", "comparison", "council", "extended", "brainstorm", "research"]] = None
    # "default" = whatever the project or council says
    default_profile: Optional[Literal["default", "auto", "economy", "balanced", "high", "maximum"]] = None
    default_resources: Optional[Resources] = None


class SpecialistsIn(BaseModel):
    research: Optional[str] = Field(default=None, max_length=200)
    engineering: Optional[str] = Field(default=None, max_length=200)
    strategy: Optional[str] = Field(default=None, max_length=200)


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
        problems.append("Each council member may appear only once. To add the same model again, give it its own seat (model#2).")
    if "#" in chairman:
        problems.append("The chairman is a model, not a seat.")
    bad_ids = [m for m in [*models, chairman] if not MODEL_ID_RE.match(m)]
    if bad_ids:
        problems.append(f"Invalid model ID: {', '.join(bad_ids)}")
    stray = [m for m in data["reasoning"] if m not in models and m not in (chairman, intelligence.CHAIRMAN_KEY)]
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
        _check_efforts({chairman if m == intelligence.CHAIRMAN_KEY else m: e for m, e in data["reasoning"].items()})
        data["warning"] = None
    else:
        data["warning"] = f"Saved, but model availability could not be verified ({check['error']})."
    return data


def _check_efforts(efforts: Dict[str, str]) -> None:
    """A saved effort must be one the model offers; it is never saved as something else."""
    wrong = []
    for model, effort in efforts.items():
        levels, _ = intelligence.supported_efforts(model)
        if effort not in levels:
            wrong.append(f"{model} offers {', '.join(levels) or 'no adjustable effort'}, not {effort}")
    if wrong:
        raise HTTPException(status_code=422, detail={"message": "Unsupported reasoning level: " + "; ".join(wrong) + "."})


async def _require_models(models: List[str]) -> None:
    bad = [m for m in models if not MODEL_ID_RE.match(m) or "#" in m]
    if bad:
        raise HTTPException(status_code=422, detail={"message": f"Invalid model ID: {', '.join(bad)}"})
    check = await models_catalog.check_models(models)
    if check["verified"] and check["missing"]:
        raise HTTPException(status_code=422, detail={
            "message": "Not available on OpenRouter: " + ", ".join(check["missing"]) + ". Nothing was substituted."})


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


@app.post("/api/settings/offer/dismiss")
async def dismiss_offer():
    """Stop suggesting the updated council. It stays in the list of saved councils."""
    settings_store.dismiss_offer()
    return settings_store.load()


@app.put("/api/settings/specialists")
async def update_specialists(body: SpecialistsIn):
    """Preferred model per kind of work, used by automatic routing and research."""
    changes = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items() if v.strip()}
    await _require_models(list(changes.values()))
    settings_store.update_specialists(changes)
    return settings_store.load()


@app.get("/api/intelligence")
async def get_intelligence():
    """Profiles, and the reasoning levels each configured model offers (with where that comes from)."""
    await models_catalog.get_catalog()
    settings = settings_store.load()
    models = [m for c in settings["configs"] for m in settings_store.all_models(c)] + list(settings["specialists"].values())
    return {
        "profiles": [{"id": k, "name": n, "description": d} for k, (n, d) in intelligence.PROFILE_INFO.items()],
        "models": intelligence.describe_models(dict.fromkeys(models)),
    }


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
    return {**conversation, "costs": costs, "active_run": active,
            "interrupted": None if active else runs.interrupted_summary(conversation)}


# --- Questions and rounds (the work is in runs.py) ---------------------------

@app.post("/api/conversations/{conversation_id}/estimate")
async def estimate_message(conversation_id: str, request: EstimateRequest):
    """
    Preview what a question would do and cost. Nothing is sent or reserved.
    Returns the plan (mode, models, reasoning effort, research), the itemised
    upper bound, limit status, balance, and any rule that would block it.
    """
    return await runs.estimate_question(conversation_id, request)


@app.post("/api/conversations/{conversation_id}/message")
async def send_message(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and run the chosen mode.
    Returns the complete response with all stages and its cost.
    """
    started = await runs.start_run(conversation_id, request)
    # Shielded: a dropped client doesn't cancel calls that are already paid for
    return await asyncio.shield(started["task"])


# Long steps can be silent for minutes; phones and proxies drop a connection on which nothing arrives
KEEP_ALIVE_SECONDS = 15


def _sse(queue: asyncio.Queue) -> StreamingResponse:
    async def event_generator():
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), KEEP_ALIVE_SECONDS)
            except asyncio.TimeoutError:
                yield ": still working\n\n"
                continue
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
    started = await runs.start_run(conversation_id, request)
    return _sse(started["queue"])


# --- Extended council rounds -------------------------------------------------

@app.post("/api/conversations/{conversation_id}/rounds/estimate")
async def estimate_round(conversation_id: str, request: RoundRequest):
    """Cost of one more deliberation round. Always needs confirmation."""
    return await runs.estimate_round(conversation_id, request)


@app.post("/api/conversations/{conversation_id}/rounds/stream")
async def run_round_stream(conversation_id: str, request: RunRoundRequest):
    """
    Run one approved round. Every member who answered in stage 1 responds,
    then the chairman updates the synthesis. Earlier stages are preserved.
    """
    return _sse((await runs.start_round(conversation_id, request))["queue"])


# --- Project workspaces -------------------------------------------------------

class ProjectIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=projects.MAX_INSTRUCTIONS)


class RetrievalIn(Strict):
    enabled: Optional[bool] = None
    max_context_chars: Optional[int] = Field(default=None, ge=1000, le=200_000)  # null = automatic


class ProjectBudgetIn(Strict):
    daily_usd: Optional[float] = Field(default=None, ge=0, le=10_000)
    monthly_usd: Optional[float] = Field(default=None, ge=0, le=100_000)


class ProjectPatch(Strict):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=2000)
    instructions: Optional[str] = Field(default=None, max_length=projects.MAX_INSTRUCTIONS)
    retrieval: Optional[RetrievalIn] = None
    # Overrides for this project; an explicit null returns to the council's setting
    profile: Optional[Profile] = None
    efforts: Optional[Dict[str, Effort]] = None
    chairman: Optional[str] = Field(default=None, max_length=200)
    specialists: Optional[SpecialistsIn] = None
    budget: Optional[ProjectBudgetIn] = None
    # Other projects whose material may be used here (the owner's authorisation, one way)
    linked_projects: Optional[List[str]] = Field(default=None, max_length=50)
    investigation: Optional[Depth] = None
    approach: Optional[Approach] = None    # how research is shared out
    resources: Optional[Resources] = None  # how much money a question may use


class EntryDetails(BaseModel):
    rationale: Optional[str] = Field(default=None, max_length=8000)
    alternatives: Optional[str] = Field(default=None, max_length=8000)
    evidence: Optional[str] = Field(default=None, max_length=8000)
    evidence_against: Optional[str] = Field(default=None, max_length=8000)
    reconsider_if: Optional[str] = Field(default=None, max_length=4000)
    conditions: Optional[str] = Field(default=None, max_length=4000)
    delegate: Optional[str] = Field(default=None, max_length=200)


class OwnerEntryIn(EntryDetails):
    kind: Literal["decision", "hypothesis", "rejected", "question", "founder_statement", "assumption", "parked",
                  "conflict", "risk", "priority", "opportunity", "dependency"]
    text: str = Field(..., min_length=1, max_length=20_000)
    note: str = Field(default="", max_length=4000)
    # The entry this responds to, e.g. the AI recommendation being decided or rejected
    based_on: Optional[str] = None
    # Decisions only: final (default), conditional or delegated; and the decision this one replaces
    decision_type: Optional[Literal["final", "conditional", "delegated"]] = None
    supersedes: Optional[str] = None
    # Required for decisions: the owner explicitly confirms this is their decision
    owner_confirmed: bool = False


class AiEntryIn(BaseModel):
    """A verbatim quote from a stored AI output, saved as a recommendation, hypothesis or question."""
    kind: Literal["recommendation", "hypothesis", "question", "assumption", "conflict", "risk", "opportunity", "dependency"]
    conversation_id: str
    message_index: int = Field(..., ge=0)
    part: Dict[str, Any]
    quote: str = Field(..., min_length=1, max_length=20_000)
    note: str = Field(default="", max_length=4000)


class EntryPatch(EntryDetails):
    text: Optional[str] = Field(default=None, min_length=1, max_length=20_000)
    note: Optional[str] = Field(default=None, max_length=4000)
    resolved: Optional[bool] = None


class DocumentPatch(BaseModel):
    collection: str = Field(..., max_length=60)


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


async def _reindex_entries(project_id: str) -> None:
    try:
        await run_in_threadpool(knowledge.index_entries, project_id)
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
        "spending": spending.project_spend(project_id),
        "conversations": [c for c in storage.list_conversations() if c.get("project_id") == project_id],
    }


@app.patch("/api/projects/{project_id}")
async def update_project(project_id: str, body: ProjectPatch):
    _require_project(project_id)
    changes = body.model_dump(exclude_none=True)
    for key in ("profile", "chairman", "investigation", "approach", "resources"):
        if key in body.model_fields_set and getattr(body, key) in (None, ""):
            changes[key] = None
    if body.budget is not None:
        changes["budget"] = body.budget.model_dump()  # null = no project limit
    if "specialists" in changes:
        changes["specialists"] = {k: v.strip() for k, v in changes["specialists"].items() if v.strip()}
    await _require_models([m for m in [changes.get("chairman"), *changes.get("specialists", {}).values()] if m])
    if "efforts" in changes:
        _check_efforts({m: e for m, e in changes["efforts"].items() if m != intelligence.CHAIRMAN_KEY})
    if "name" in changes:
        changes["name"] = changes["name"].strip()
    if "retrieval" in changes:
        changes["retrieval"] = body.retrieval.model_dump(exclude_unset=True)
        if changes["retrieval"].get("enabled", True) is None:
            del changes["retrieval"]["enabled"]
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
    media = {"json": "application/json; charset=utf-8", "markdown": "text/markdown; charset=utf-8",
             "text": "text/plain; charset=utf-8", "code": "text/plain; charset=utf-8", "pdf": "application/pdf",
             }.get(meta["kind"], "application/octet-stream")
    # Streamed from disk, byte for byte
    return FileResponse(path, media_type=media, headers=_attachment(name))


def _attachment(filename: str) -> Dict[str, str]:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", filename) or "download"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"}


@app.patch("/api/projects/{project_id}/documents/{document_id}")
async def update_document(project_id: str, document_id: str, body: DocumentPatch):
    """Move a document into a collection ("" = none). Its content can't be edited."""
    _require_document(project_id, document_id)
    return projects.set_collection(project_id, document_id, body.collection.strip())


@app.get("/api/projects/{project_id}/compare")
async def compare_documents(project_id: str, left: str, right: str,
                            left_version: Optional[int] = None, right_version: Optional[int] = None):
    """Line differences between two documents, or two versions of one."""
    _require_document(project_id, left)
    _require_document(project_id, right)
    try:
        return await run_in_threadpool(
            knowledge.compare_documents, project_id, (left, left_version), (right, right_version))
    except projects.ProjectError as e:
        raise _project_error(e)


@app.get("/api/projects/{project_id}/chronology")
async def get_chronology(project_id: str, q: str = Query(default="", max_length=500)):
    """Dated events from documents and the register, oldest first."""
    _require_project(project_id)
    return await run_in_threadpool(knowledge.chronology, project_id, q)


@app.get("/api/projects/{project_id}/conflicts")
async def get_conflicts(project_id: str):
    """Statements that may contradict each other. Candidates for the owner to judge, found without any model."""
    _require_project(project_id)
    return await run_in_threadpool(knowledge.possible_conflicts, project_id)


@app.get("/api/projects/{project_id}/brief")
async def get_brief(project_id: str, linked: bool = False):
    """The chief of staff's view of the project, assembled from stored records. Free."""
    _require_project(project_id)
    return await run_in_threadpool(chief_of_staff.brief, project_id, linked)


@app.get("/api/projects/{project_id}/brief.md")
async def get_brief_markdown(project_id: str, linked: bool = False):
    """The same brief as a Markdown hand-off for another session or assistant."""
    _require_project(project_id)
    text = await run_in_threadpool(chief_of_staff.brief_markdown, project_id, linked)
    return Response(text, media_type="text/markdown; charset=utf-8", headers=_attachment("project-brief.md"))


@app.delete("/api/projects/{project_id}/documents/{document_id}")
async def delete_document(project_id: str, document_id: str):
    _require_document(project_id, document_id)
    projects.delete_document(project_id, document_id)
    try:
        await run_in_threadpool(knowledge.remove_document, document_id)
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
    for key in ("decision_type", "supersedes", *projects.DETAIL_FIELDS):
        value = getattr(body, key)
        if value and value.strip():
            entry[key] = value.strip()
    if body.kind == "decision":
        entry["owner_confirmed"] = body.owner_confirmed
    try:
        created = projects.add_entry(project_id, entry)
    except projects.ProjectError as e:
        raise _project_error(e)
    await _reindex_entries(project_id)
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
    await _reindex_entries(project_id)
    return created


@app.get("/api/projects/{project_id}/entries/{entry_id}/history")
async def entry_history(project_id: str, entry_id: str):
    """How a decision evolved: every linked entry, oldest first, including replaced ones."""
    _require_project(project_id)
    chain = projects.decision_history(project_id, entry_id)
    if not chain:
        raise HTTPException(status_code=404, detail="Entry not found")
    return chain


@app.patch("/api/projects/{project_id}/entries/{entry_id}")
async def update_entry(project_id: str, entry_id: str, body: EntryPatch):
    _require_project(project_id)
    try:
        updated = projects.update_entry(project_id, entry_id, body.model_dump(exclude_none=True))
    except projects.ProjectError as e:
        raise _project_error(e)
    if updated is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    await _reindex_entries(project_id)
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
    await _reindex_entries(project_id)
    return {"deleted": entry_id}


@app.get("/api/projects/{project_id}/search")
async def search_project(
    project_id: str,
    q: str = Query(..., min_length=1, max_length=500),
    types: Optional[str] = Query(default=None, pattern=r"^(document|entry|conversation)(,(document|entry|conversation))*$"),
    collection: Optional[str] = Query(default=None, max_length=60),
    linked: bool = False,
):
    """
    Search by keywords and by meaning over this project's documents, knowledge
    entries and conversations; `linked` adds the projects the owner linked to it.
    """
    project = _require_project(project_id)
    names = {p["id"]: p["name"] for p in projects.list_projects()}
    others = [i for i in project["linked_projects"] if i in names] if linked else None
    results = await run_in_threadpool(
        knowledge.search, project_id, q, limit=30, source_types=types.split(",") if types else None,
        collection=collection, linked_projects=others)
    return [{**r, "reference": knowledge.reference(r), "project_name": names.get(r["project_id"])} for r in results]


# --- Research library ---------------------------------------------------------

@app.get("/api/research")
async def list_research(project_id: Optional[str] = None):
    """Stored research reports of one project (or of no project), newest first."""
    if project_id:
        _require_project(project_id)
    return [research.summary(r) for r in await run_in_threadpool(research.list_records, project_id)]


@app.get("/api/research/{research_id}")
async def get_research(research_id: str):
    record = research.get(research_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Research not found")
    return record


@app.delete("/api/research/{research_id}")
async def delete_research(research_id: str):
    """Remove a report from the library. The conversation it came from keeps its copy."""
    if not research.delete(research_id):
        raise HTTPException(status_code=404, detail="Research not found")
    return {"deleted": research_id}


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
    await runs.reindex(conversation_id)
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
    project_names = {p["id"]: p["name"] for p in projects.list_projects()}
    for row in data["by_project"]:
        row["name"] = project_names.get(row["project_id"], "Deleted project")
    agent_names = {f"agent:{a['id']}": a["name"] for a in agents.list_agents()}
    for row in data["by_source"]:
        row["name"] = "You" if row["source"] == "owner" else agent_names.get(row["source"], "Removed assistant")
    data["limit_status"] = spending.limit_status()
    data["resources"] = resources.describe(settings_store.resource_amounts())
    # Offered to the owner to review and save; nothing here applies by itself
    data["proposed"] = {"limits": settings_store.PROPOSED_SPENDING, "autonomous": settings_store.PROPOSED_AUTONOMOUS}
    data["balance"] = await spending.get_balance()
    return data


@app.get("/api/spending/balance")
async def get_balance(refresh: bool = False):
    return await spending.get_balance(force=refresh)


@app.put("/api/spending/limits")
async def update_spending_limits(limits: SpendingLimitsIn):
    data = limits.model_dump(exclude_none=True)
    if "autonomous_daily_usd" in limits.model_fields_set:
        data["autonomous_daily_usd"] = limits.autonomous_daily_usd  # null = no separate daily limit
    amounts = {**settings_store.resource_amounts(), **{p: data[f"resource_{p}_usd"] for p in resources.PROFILES if f"resource_{p}_usd" in data}}
    if [amounts[p] for p in resources.PROFILES] != sorted(amounts.values()):
        raise HTTPException(status_code=422, detail={"message": "Each resource profile must allow at least as much as the one before it."})
    if "timezone" in data:
        try:
            ZoneInfo(data["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(status_code=422, detail={"message": f"Unknown time zone: {data['timezone']}"})
    return settings_store.update_spending_limits(data)


@app.post("/api/spending/reconcile")
async def reconcile_spending():
    """Ask OpenRouter (read-only, free) what calls with an unknown outcome really cost, and compare the totals."""
    return await spending.reconcile()


# --- External assistants ------------------------------------------------------

class AgentIn(Strict):
    name: str = Field(..., min_length=1, max_length=60)
    scopes: List[Literal["consult", "research", "knowledge"]] = Field(default_factory=list)
    project_ids: List[str] = Field(default_factory=list, max_length=100)
    per_request_usd: float = Field(default=0, ge=0, le=1_000)
    daily_usd: float = Field(default=0, ge=0, le=1_000)
    monthly_usd: float = Field(default=0, ge=0, le=10_000)


class AgentPatch(Strict):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    scopes: Optional[List[Literal["consult", "research", "knowledge"]]] = None
    project_ids: Optional[List[str]] = Field(default=None, max_length=100)
    per_request_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    daily_usd: Optional[float] = Field(default=None, ge=0, le=1_000)
    monthly_usd: Optional[float] = Field(default=None, ge=0, le=10_000)
    enabled: Optional[bool] = None


@app.get("/api/agents")
async def list_agents():
    """Assistants with access, their spending, and the latest activity. Tokens are never shown again."""
    return {
        "agents": [{**a, "spent": spending.agent_spend(a["id"])} for a in agents.list_agents()],
        "scopes": agents.SCOPES, "activity": agents.activity(60), "limits": spending.limit_status(),
    }


@app.post("/api/agents")
async def create_agent(body: AgentIn):
    """Create an access token. The response is the only time the token is visible."""
    for pid in body.project_ids:
        _require_project(pid)
    data = body.model_dump()
    return agents.create(data.pop("name").strip(), data)


@app.patch("/api/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentPatch):
    for pid in body.project_ids or []:
        _require_project(pid)
    saved = agents.update(agent_id, body.model_dump(exclude_none=True))
    if saved is None:
        raise HTTPException(status_code=404, detail="Assistant not found")
    return saved


@app.delete("/api/agents/{agent_id}")
async def delete_agent(agent_id: str):
    if not agents.delete(agent_id):
        raise HTTPException(status_code=404, detail="Assistant not found")
    oauth.forget(agent_id)
    return {"deleted": agent_id}


@app.post("/mcp", include_in_schema=False)
async def mcp_endpoint(request: Request):
    return await mcp_server.handle(request)


@app.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
async def mcp_other_methods():
    return Response(status_code=405, headers={"Allow": "POST"})


app.include_router(oauth.router)
app.include_router(sources_api.router)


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
