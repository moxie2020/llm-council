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

from . import storage, auth, settings_store, models_catalog
from .config import CORS_ORIGINS, FRONTEND_DIST, MAX_COUNCIL_SIZE
from .council import run_full_council, generate_conversation_title, stage1_collect_responses, stage2_collect_rankings, stage3_synthesize_final, calculate_aggregate_rankings

app = FastAPI(title="LLM Council API", docs_url=None, redoc_url=None, openapi_url=None)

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
        warning = f"Model availability could not be verified ({check['error']}). Running the council as configured."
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
    return conversation


@app.post("/api/conversations/{conversation_id}/message")
async def send_message(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and run the 3-stage council process.
    Returns the complete response with all stages.
    """
    # Check if conversation exists
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Check if this is the first message
    is_first_message = len(conversation["messages"]) == 0

    # Verify the active council before doing anything
    council = await _prepare_council()
    if council["error"]:
        raise HTTPException(status_code=409, detail=council["error"])
    config = council["config"]

    # Add user message
    storage.add_user_message(conversation_id, request.content)

    # If this is the first message, generate a title
    if is_first_message:
        title = await generate_conversation_title(request.content)
        storage.update_conversation_title(conversation_id, title)

    # Run the 3-stage council process
    stage1_results, stage2_results, stage3_result, metadata = await run_full_council(
        request.content,
        config["council_models"],
        config["chairman_model"],
        council["reasoning"],
    )
    metadata = {
        **metadata,
        "council": council["record"],
        "failed_models": _failed_models(config["council_models"], stage1_results),
        "warning": council["warning"],
    }

    # Add assistant message with all stages
    storage.add_assistant_message(
        conversation_id,
        stage1_results,
        stage2_results,
        stage3_result,
        council["record"]
    )

    # Return the complete response with metadata
    return {
        "stage1": stage1_results,
        "stage2": stage2_results,
        "stage3": stage3_result,
        "metadata": metadata
    }


@app.post("/api/conversations/{conversation_id}/message/stream")
async def send_message_stream(conversation_id: str, request: SendMessageRequest):
    """
    Send a message and stream the 3-stage council process.
    Returns Server-Sent Events as each stage completes.
    """
    # Check if conversation exists
    conversation = storage.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Check if this is the first message
    is_first_message = len(conversation["messages"]) == 0

    async def event_generator():
        try:
            # Verify the active council before doing anything
            council = await _prepare_council()
            if council["error"]:
                yield f"data: {json.dumps({'type': 'error', 'message': council['error']})}\n\n"
                return
            config = council["config"]
            models = config["council_models"]
            reasoning = council["reasoning"]
            yield f"data: {json.dumps({'type': 'council', 'data': council['record'], 'warning': council['warning']})}\n\n"

            # Add user message
            storage.add_user_message(conversation_id, request.content)

            # Start title generation in parallel (don't await yet)
            title_task = None
            if is_first_message:
                title_task = asyncio.create_task(generate_conversation_title(request.content))

            # Stage 1: Collect responses
            yield f"data: {json.dumps({'type': 'stage1_start'})}\n\n"
            stage1_results = await stage1_collect_responses(request.content, models, reasoning)
            yield f"data: {json.dumps({'type': 'stage1_complete', 'data': stage1_results, 'failed_models': _failed_models(models, stage1_results)})}\n\n"

            # Stage 2: Collect rankings
            yield f"data: {json.dumps({'type': 'stage2_start'})}\n\n"
            stage2_results, label_to_model = await stage2_collect_rankings(request.content, stage1_results, models, reasoning)
            aggregate_rankings = calculate_aggregate_rankings(stage2_results, label_to_model)
            yield f"data: {json.dumps({'type': 'stage2_complete', 'data': stage2_results, 'metadata': {'label_to_model': label_to_model, 'aggregate_rankings': aggregate_rankings}, 'failed_models': _failed_models(models, stage2_results)})}\n\n"

            # Stage 3: Synthesize final answer
            yield f"data: {json.dumps({'type': 'stage3_start'})}\n\n"
            stage3_result = await stage3_synthesize_final(request.content, stage1_results, stage2_results, config["chairman_model"], reasoning)
            yield f"data: {json.dumps({'type': 'stage3_complete', 'data': stage3_result})}\n\n"

            # Wait for title generation if it was started
            if title_task:
                title = await title_task
                storage.update_conversation_title(conversation_id, title)
                yield f"data: {json.dumps({'type': 'title_complete', 'data': {'title': title}})}\n\n"

            # Save complete assistant message
            storage.add_assistant_message(
                conversation_id,
                stage1_results,
                stage2_results,
                stage3_result,
                council["record"]
            )

            # Send completion event
            yield f"data: {json.dumps({'type': 'complete'})}\n\n"

        except Exception as e:
            # Send error event
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"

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
