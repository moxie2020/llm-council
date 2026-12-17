"""FastAPI backend for LLM Council."""

from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, HTMLResponse, RedirectResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Literal
from html import escape
import os
import re
import uuid
import json
import asyncio

from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import storage, auth, settings_store, models_catalog, spending
from .run_context import current_run
from .config import CORS_ORIGINS, FRONTEND_DIST, MAX_COUNCIL_SIZE
from .council import (
    MODES, ROUND_KINDS, MAX_ROUNDS, generate_conversation_title, stage1_collect_responses,
    stage2_collect_rankings, stage3_synthesize_final, calculate_aggregate_rankings, dissent_record, run_round,
)

@asynccontextmanager
async def lifespan(_app):
    # Runs that were in progress when the server stopped can't be resumed;
    # their in-flight calls stay counted at their upper bound.
    recovered = spending.recover_interrupted()
    if recovered:
        print(f"Marked {recovered} interrupted council run(s) after restart")
    yield


app = FastAPI(title="LLM Council API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

# Paths reachable without logging in
PUBLIC_PATHS = {"/login", "/api/health", "/favicon.ico", "/vite.svg"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Gate every route behind the owner's password, except login and health."""
    path = request.url.path
    if request.method != "OPTIONS" and path not in PUBLIC_PATHS:
        if not auth.verify_session_token(request.cookies.get(auth.COOKIE_NAME)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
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
    ip = request.client.host if request.client else "unknown"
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
    """Request to create a new conversation."""
    pass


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


class Conversation(BaseModel):
    """Full conversation with all messages."""
    id: str
    created_at: str
    title: str
    messages: List[Dict[str, Any]]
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
    """Health check endpoint (unauthenticated, used by Render)."""
    return {"status": "ok", "service": "LLM Council API"}


@app.get("/api/conversations", response_model=List[ConversationMetadata])
async def list_conversations():
    """List all conversations (metadata only)."""
    return storage.list_conversations()


@app.post("/api/conversations", response_model=Conversation)
async def create_conversation(request: CreateConversationRequest):
    """Create a new conversation."""
    conversation_id = str(uuid.uuid4())
    conversation = storage.create_conversation(conversation_id)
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


def _question_estimator(content: str, council: Dict[str, Any], mode: str, include_title: bool):
    return lambda: spending.estimate_run(
        content, council["config"], include_title=include_title, mode=mode,
        single_model=council["members"][0] if mode == "single" else None,
        perspectives=council["perspectives"],
    )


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
    return await _estimate_response(
        council, _question_estimator(request.content, council, request.mode, len(conversation["messages"]) == 0)
    )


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
    try:
        estimate = await _question_estimator(request.content, council, request.mode, is_first_message)()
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
    return _launch(run_id, lambda emit: _run_council_job(
        run_id, conversation_id, request.content, council, estimate, emit
    ))


async def _tracked(run_id: str, reserved: float, reasoning: Dict[str, str], emit, body) -> Dict[str, Any]:
    """
    Run `body(tracker)` under a spending tracker, then settle the run and emit
    its cost. Every paid call inside goes through the tracker; none is retried.
    """
    tracker = spending.RunTracker(run_id, reserved, reasoning)
    current_run.set(tracker)  # task-local; inherited by tasks created below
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


async def _run_council_job(run_id, conversation_id, content, council, estimate, emit) -> Dict[str, Any]:
    """Run the chosen mode. Stage 1 answers are always independent and in parallel."""
    config = council["config"]
    mode = council["record"]["mode"]
    models = council["members"]
    reasoning = council["reasoning"]
    record = {**council["record"], "run_id": run_id}

    async def body(tracker):
        emit({
            "type": "council", "data": council["record"], "warning": council["warning"],
            "run_id": run_id, "mode": mode,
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

        storage.add_assistant_message(
            conversation_id, stage1_results, stage2_results, stage3_result, record,
            mode=mode, metadata=metadata, failed_models=failed,
        )
        return {
            "stage1": stage1_results, "stage2": stage2_results, "stage3": stage3_result,
            "metadata": {
                **metadata, "mode": mode, "council": council["record"], "failed_models": failed,
                "skipped_calls": tracker.refused, "warning": council["warning"], "run_id": run_id,
            },
        }

    return await _tracked(run_id, estimate["total_usd"], config.get("reasoning") or {}, emit, body)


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
    return {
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
    )


@app.post("/api/conversations/{conversation_id}/rounds/estimate")
async def estimate_round(conversation_id: str, request: RoundRequest):
    """Cost of one more rebuttal or reconsideration round. Always needs confirmation."""
    ctx = await _round_context(conversation_id, request.kind)
    return await _estimate_response(ctx, _round_estimator(ctx, request.kind), force_confirmation=True)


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
                  "estimate": {"total_usd": estimate["total_usd"], "by_model": estimate["by_model"]}})
            msg = ctx["message"]
            result = await run_round(
                request.kind, ctx["question"], msg["stage1"], msg.get("stage2") or [], ctx["rounds"],
                ctx["previous"], ctx["chairman"], ctx["reasoning"],
                on_members_done=lambda r: emit({"type": "round_responses", "data": r}),
            )
            result.update(run_id=run_id, number=len(ctx["rounds"]) + 1)
            storage.append_round(conversation_id, ctx["index"], result)
            emit({"type": "round_complete", "data": result})
            return {"round": result}

        return await _tracked(run_id, estimate["total_usd"], ctx["effort"], emit, body)

    return _sse(_launch(run_id, job)["queue"])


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
