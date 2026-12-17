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
from .council import run_full_council, generate_conversation_title, stage1_collect_responses, stage2_collect_rankings, stage3_synthesize_final, calculate_aggregate_rankings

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


class EstimateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=100_000)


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


class UiPrefsIn(BaseModel):
    theme: Optional[Literal["system", "light", "dark"]] = None
    expand_stages: Optional[Literal["final_only", "all"]] = None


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


@app.get("/api/models")
async def list_models(refresh: bool = False):
    """Live OpenRouter catalog with pricing (USD per 1M tokens) and reasoning support."""
    return await models_catalog.get_catalog(force_refresh=refresh)


@app.post("/api/models/validate")
async def validate_models(request: ValidateModelsIn):
    return await models_catalog.check_models(request.models)


async def _prepare_council() -> Dict[str, Any]:
    """
    Load the active configuration and verify every model is available.
    Returns {'config', 'reasoning', 'record', 'error', 'warning'}.
    """
    config = settings_store.get_active_config()
    check = await models_catalog.check_models(settings_store.all_models(config))
    error = warning = None
    if check["verified"] and check["missing"]:
        error = (
            "The council did not run. These models are not available on OpenRouter: "
            + ", ".join(check["missing"])
            + ". Choose replacements in Settings. No substitute models are used."
        )
    elif not check["verified"]:
        warning = f"Model availability could not be verified ({check['error']})."
    return {
        "config": config,
        "reasoning": settings_store.reasoning_params(config),
        "record": {
            "config_id": config["id"],
            "config_name": config["name"],
            "council_models": config["council_models"],
            "chairman_model": config["chairman_model"],
            "reasoning": config.get("reasoning") or {},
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


@app.post("/api/conversations/{conversation_id}/estimate")
async def estimate_message(conversation_id: str, request: EstimateRequest):
    """
    Preview what a question would cost. Nothing is sent or reserved.
    Returns the itemised upper-bound estimate, limit status, OpenRouter
    balance, whether confirmation is needed, and any rule that would block it.
    """
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    council = await _prepare_council()
    limits = spending.limit_status()
    result: Dict[str, Any] = {
        "council": council["record"],
        "estimate": None,
        "blocked": None,
        "requires_confirmation": False,
        "limits": limits,
        "balance": await spending.get_balance(),
        "warnings": [w for w in [council["warning"]] if w],
    }
    if council["error"]:
        result["blocked"] = {"code": "model_unavailable", "message": council["error"]}
        return result
    try:
        estimate = await spending.estimate_run(
            request.content, council["config"], include_title=len(conversation["messages"]) == 0
        )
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
        stored_limits["always_confirm"] or total > stored_limits["confirm_threshold_usd"]
    )
    balance = result["balance"]
    available = _cheapest_bound([balance.get("credits_remaining_usd"), balance.get("key_limit_remaining_usd")])
    if available is not None and available < total:
        result["warnings"].append(
            f"Your OpenRouter balance (${available:.2f}) is below this run's maximum cost (${total:.2f}). "
            "Some calls may be refused. Credits are never bought automatically."
        )
    return result


async def _start_run(conversation_id: str, request: SendMessageRequest) -> Dict[str, Any]:
    """
    Validate, estimate and reserve; then start the council as a background job.
    Raises HTTPException with a structured detail if any rule blocks the run.
    """
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    is_first_message = len(conversation["messages"]) == 0

    council = await _prepare_council()
    if council["error"]:
        raise _blocked(409, {"code": "model_unavailable", "message": council["error"]})
    try:
        estimate = await spending.estimate_run(request.content, council["config"], include_title=is_first_message)
    except spending.CostBoundError as e:
        raise _blocked(503, {"code": "no_cost_bound", "message": str(e)})
    try:
        run_id = spending.reserve(
            conversation_id, request.idempotency_key, estimate, request.approved_max_usd,
            council["config"]["name"],
        )
    except spending.SpendingBlocked as e:
        raise _blocked(e.status, e.detail())

    # Reserved: from here on the run proceeds even if the client disconnects
    storage.add_user_message(conversation_id, request.content)
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        _run_council_job(run_id, conversation_id, request.content, council, estimate, queue.put_nowait)
    )
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)
    return {"run_id": run_id, "queue": queue, "task": task}


async def _run_council_job(run_id, conversation_id, content, council, estimate, emit) -> Dict[str, Any]:
    """Run the 3-stage council under a spending tracker. Never retries."""
    config = council["config"]
    models = config["council_models"]
    reasoning = council["reasoning"]
    tracker = spending.RunTracker(run_id, estimate["total_usd"], config.get("reasoning") or {})
    current_run.set(tracker)  # task-local; inherited by tasks created below

    status, error = "completed", None
    result: Dict[str, Any] = {}
    try:
        emit({
            "type": "council", "data": council["record"], "warning": council["warning"],
            "run_id": run_id,
            "estimate": {"total_usd": estimate["total_usd"], "by_model": estimate["by_model"]},
        })

        title_task = None
        if estimate["title_enabled"]:
            title_task = asyncio.create_task(generate_conversation_title(content))

        # Stage 1: Collect responses
        emit({"type": "stage1_start"})
        stage1_results = await stage1_collect_responses(content, models, reasoning)
        emit({"type": "stage1_complete", "data": stage1_results,
              "failed_models": _failed_models(models, stage1_results)})

        if not stage1_results:
            # Same rule as run_full_council: no answers, no ranking or synthesis
            stage2_results, label_to_model, aggregate_rankings = [], {}, []
            stage3_result = {"model": "error", "response": "All models failed to respond. Please try again."}
            emit({"type": "stage3_complete", "data": stage3_result})
        else:
            # Stage 2: Collect rankings
            emit({"type": "stage2_start"})
            stage2_results, label_to_model = await stage2_collect_rankings(content, stage1_results, models, reasoning)
            aggregate_rankings = calculate_aggregate_rankings(stage2_results, label_to_model)
            emit({"type": "stage2_complete", "data": stage2_results,
                  "metadata": {"label_to_model": label_to_model, "aggregate_rankings": aggregate_rankings},
                  "failed_models": _failed_models(models, stage2_results)})

            # Stage 3: Synthesize final answer
            emit({"type": "stage3_start"})
            stage3_result = await stage3_synthesize_final(
                content, stage1_results, stage2_results, config["chairman_model"], reasoning
            )
            emit({"type": "stage3_complete", "data": stage3_result})

        if title_task:
            title = await title_task
            storage.update_conversation_title(conversation_id, title)
            emit({"type": "title_complete", "data": {"title": title}})

        storage.add_assistant_message(
            conversation_id, stage1_results, stage2_results, stage3_result,
            {**council["record"], "run_id": run_id},
        )
        result = {
            "stage1": stage1_results, "stage2": stage2_results, "stage3": stage3_result,
            "metadata": {
                "label_to_model": label_to_model, "aggregate_rankings": aggregate_rankings,
                "council": council["record"], "failed_models": _failed_models(models, stage1_results),
                "skipped_calls": tracker.refused, "warning": council["warning"], "run_id": run_id,
            },
        }
    except asyncio.CancelledError:
        status, error = "interrupted", "cancelled"
        raise
    except Exception as e:
        status, error = "failed", f"{type(e).__name__}: {e}"
        print(f"Council run {run_id} failed: {error}")
        emit({"type": "error", "message": "The council run failed. Spending so far has been recorded."})
    finally:
        spending.finish_run(run_id, status, error)
        cost = spending.get_run(run_id)
        result.setdefault("metadata", {})["cost"] = cost
        emit({"type": "cost", "data": cost, "skipped_calls": tracker.refused})
        if status == "completed":
            emit({"type": "complete"})
        emit(None)
    return result


@app.post("/api/conversations/{conversation_id}/message")
async def send_message(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and run the 3-stage council process.
    Returns the complete response with all stages and its cost.
    """
    started = await _start_run(conversation_id, request)
    # Shielded: a dropped client doesn't cancel calls that are already paid for
    return await asyncio.shield(started["task"])


@app.post("/api/conversations/{conversation_id}/message/stream")
async def send_message_stream(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and stream the 3-stage council process.
    Returns Server-Sent Events as each stage completes. If the client
    disconnects, the run continues and is saved to the conversation.
    """
    started = await _start_run(conversation_id, request)
    queue = started["queue"]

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
