"""Sign-in for external assistants that connect with OAuth (ChatGPT, Claude and others).

A small OAuth 2.1 authorization server for the /mcp endpoint only: metadata
(RFC 8414, RFC 9728), client identification by metadata document or dynamic
registration, authorization code with PKCE S256, resource indicators (RFC
8707), issuer identification (RFC 9207), one-hour access tokens and rotating
refresh tokens.

The owner approves each assistant on a consent page, behind the app's own
login, and chooses there what it may do. Approval creates an ordinary entry
under External assistants, with no spending allowance. Only hashes are stored.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from html import escape
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import agents, auth, projects, research
from .config import OAUTH_PATH, PUBLIC_URL
from .durable import atomic_write_json

router = APIRouter()
PUBLIC_PATHS = {"/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp",
                "/.well-known/oauth-authorization-server", "/oauth/register", "/oauth/token", "/oauth/revoke"}
STAY_CONNECTED = "offline_access"  # the standard scope for refresh tokens, which every connection here gets
ACCESS_PREFIX, REFRESH_PREFIX = "coa_", "cor_"
ACCESS_SECONDS, REFRESH_SECONDS, CODE_SECONDS = 3600, 60 * 86400, 300
MAX_CLIENTS = 100
MAX_REGISTRATIONS_PER_HOUR = 20  # from one address
_lock = threading.RLock()
_registrations: Dict[str, List[float]] = {}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _load() -> Dict[str, List[Dict[str, Any]]]:
    if not os.path.exists(OAUTH_PATH):
        return {"clients": [], "codes": [], "grants": []}
    with open(OAUTH_PATH) as f:
        return json.load(f)


def _save(data: Dict[str, Any]) -> None:
    now = time.time()
    data["codes"] = [c for c in data["codes"] if c["expires"] > now]
    data["grants"] = [g for g in data["grants"] if g["refresh_expires"] > now]
    used = {g["client_id"] for g in data["grants"]} | {c["client_id"] for c in data["codes"]}
    # Anyone can register, so registrations that led to nothing go after a day, or sooner when there are many:
    # the oldest first, never one the owner approved
    unused = [c["client_id"] for c in data["clients"] if c["client_id"] not in used and c["created"] > now - 86400]
    keep = used | set(unused[-max(1, MAX_CLIENTS - len(used)):])
    data["clients"] = [c for c in data["clients"] if c["client_id"] in keep]
    atomic_write_json(OAUTH_PATH, data)


def _too_many_registrations(address: str) -> bool:
    cutoff = time.time() - 3600
    with _lock:
        for known in [a for a, times in _registrations.items() if times[-1] < cutoff]:
            del _registrations[known]
        times = [t for t in _registrations.get(address, []) if t > cutoff]
        if len(times) >= MAX_REGISTRATIONS_PER_HOUR:
            return True
        _registrations[address] = [*times, time.time()]
    return False


def issuer(request: Request) -> str:
    """The app's own address. From configuration where there is one, so a forged Host header can't change it."""
    return PUBLIC_URL or str(request.base_url).rstrip("/")


def resource(request: Request) -> str:
    return issuer(request) + "/mcp"


def challenge_header(request: Request) -> str:
    return f'Bearer realm="llm-council", resource_metadata="{issuer(request)}/.well-known/oauth-protected-resource/mcp"'


# --- Metadata --------------------------------------------------------------------------

@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
async def protected_resource(request: Request):
    return {"resource": resource(request), "authorization_servers": [issuer(request)], "scopes_supported": list(agents.SCOPES),
            "bearer_methods_supported": ["header"], "resource_name": "LLM Council"}


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
async def server_metadata(request: Request):
    base = issuer(request)
    return {
        "issuer": base, "authorization_endpoint": f"{base}/oauth/authorize", "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register", "revocation_endpoint": f"{base}/oauth/revoke",
        "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
        # Clients that don't see offline_access here may never ask to stay connected
        "scopes_supported": [*agents.SCOPES, STAY_CONNECTED], "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


# --- Clients -----------------------------------------------------------------------------

def _good_redirect(uri: Any) -> bool:
    if not isinstance(uri, str) or len(uri) > 500:
        return False
    parts = urlsplit(uri)
    if parts.fragment or parts.username or not parts.hostname:
        return False
    # Programs running on the assistant's own machine listen on its loopback address
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost", "::1"))


def _same_redirect(registered: str, given: str) -> bool:
    a, b = urlsplit(registered), urlsplit(given)
    if a.scheme == "http" and a.hostname in ("127.0.0.1", "localhost", "::1"):  # any port on loopback (RFC 8252)
        return (a.scheme, a.hostname, a.path, a.query) == (b.scheme, b.hostname, b.path, b.query)
    return registered == given


def _oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/oauth/register", include_in_schema=False)
async def register(request: Request):
    """Dynamic registration. Registering gives no access: the owner still has to approve the assistant."""
    body = await request.body()
    try:
        data = json.loads(body) if len(body) < 20_000 else None
    except ValueError:
        data = None
    uris = data.get("redirect_uris") if isinstance(data, dict) else None
    if not isinstance(uris, list) or not 0 < len(uris) <= 10 or not all(map(_good_redirect, uris)):
        return _oauth_error("invalid_redirect_uri", "Give one to ten https redirect addresses.")
    if data.get("token_endpoint_auth_method", "none") != "none":
        return _oauth_error("invalid_client_metadata", "Only public clients with PKCE are supported (token_endpoint_auth_method none).")
    if _too_many_registrations(auth.client_ip(request.headers, request.client.host if request.client else None)):
        return _oauth_error("temporarily_unavailable", "Too many registrations from this address. Try again in an hour.", 429)
    client = {"client_id": "client_" + secrets.token_urlsafe(18), "name": str(data.get("client_name") or "Unnamed assistant")[:60],
              "redirect_uris": uris, "created": int(time.time())}
    with _lock:
        stored = _load()
        stored["clients"].append(client)
        _save(stored)
    return JSONResponse({"client_id": client["client_id"], "client_id_issued_at": client["created"], "client_name": client["name"],
                         "redirect_uris": uris, "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                         "response_types": ["code"]}, status_code=201, headers={"Cache-Control": "no-store"})


async def _client(client_id: str) -> Optional[Dict[str, Any]]:
    """A registered client, or one that identifies itself by a metadata document at an https address."""
    if client_id.startswith("https://") and len(client_id) <= 500 and urlsplit(client_id).path not in ("", "/"):
        try:
            status, body = await research._fetch_page(client_id)
            data = json.loads(body) if status == 200 else {}
        except Exception:
            return None
        uris = data.get("redirect_uris") if isinstance(data, dict) else None
        if not isinstance(uris, list) or data.get("client_id") != client_id or not all(map(_good_redirect, uris)):
            return None
        return {"client_id": client_id, "name": str(data.get("client_name") or "")[:60] or urlsplit(client_id).hostname,
                "redirect_uris": uris, "host": urlsplit(client_id).hostname}
    with _lock:
        return next((c for c in _load()["clients"] if hmac.compare_digest(c["client_id"].encode(), client_id.encode())), None)


# --- Consent --------------------------------------------------------------------------------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Connect an assistant - LLM Council</title><style>
*{{box-sizing:border-box}} body{{margin:0;min-height:100vh;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#f5f7fa;color:#333;padding:16px}}
main{{max-width:460px;margin:0 auto;background:#fff;padding:24px 20px;border-radius:12px;box-shadow:0 2px 12px rgba(0,0,0,.08)}}
h1{{font-size:21px;margin:0 0 8px}} h2{{font-size:16px;margin:20px 0 4px}} p{{margin:8px 0}} .muted{{color:#5b6470;font-size:14px;overflow-wrap:anywhere}}
label{{display:flex;gap:12px;align-items:center;min-height:48px;padding:6px 0}} input[type=checkbox]{{width:22px;height:22px;flex:none}}
button{{width:100%;min-height:48px;margin-top:12px;font-size:16px;border-radius:8px;border:0;background:#2f6fb8;color:#fff;font-weight:600}}
button.plain{{background:#fff;color:#333;border:1px solid #bbb}}
@media (prefers-color-scheme:dark){{body{{background:#14171c;color:#e6e8eb}}main{{background:#1f242b}}.muted{{color:#a9b2bd}}button.plain{{background:#1f242b;color:#e6e8eb;border-color:#555}}}}
</style></head><body><main>{body}</main></body></html>"""


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(body=body), status_code=status, headers={"Cache-Control": "no-store"})


def _refuse(message: str) -> HTMLResponse:
    # Never redirect to an address that hasn't been checked
    return _page(f"<h1>This connection can't be made</h1><p>{escape(message)}</p><p><a href='/'>Back to the council</a></p>", 400)


async def _checked(params: Any, request: Request) -> tuple:
    """(client, problem page, OAuth error to send back) for an authorization request."""
    client = await _client(str(params.get("client_id") or ""))
    if client is None:
        return None, _refuse("The assistant isn't registered here, or its description could not be read. "
                             "If it was connected before, remove the connection in the assistant and add it again."), None
    if not any(_same_redirect(u, str(params.get("redirect_uri") or "")) for u in client["redirect_uris"]):
        return client, _refuse("The return address doesn't match the one the assistant registered."), None
    if params.get("response_type") != "code":
        return client, None, "unsupported_response_type"
    challenge = str(params.get("code_challenge") or "")
    if params.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        return client, None, "invalid_request"
    if params.get("resource") and str(params["resource"]).rstrip("/") not in (resource(request), issuer(request)):
        return client, None, "invalid_target"
    return client, None, None


def _back(params: Any, request: Request, **values: str) -> RedirectResponse:
    uri = str(params["redirect_uri"])
    query = {**values, "iss": issuer(request), **({"state": str(params["state"])} if params.get("state") else {})}
    return RedirectResponse(f"{uri}{'&' if urlsplit(uri).query else '?'}{urlencode(query)}", status_code=303, headers={"Cache-Control": "no-store"})


FIELDS = ("client_id", "redirect_uri", "response_type", "code_challenge", "code_challenge_method", "state", "scope", "resource")


@router.get("/oauth/authorize", include_in_schema=False)
async def consent(request: Request):
    params = request.query_params
    client, problem, error = await _checked(params, request)
    if problem:
        return problem
    if error:
        return _back(params, request, error=error)
    wanted = set(str(params.get("scope") or "").split()) & set(agents.SCOPES)
    hidden = "".join(f'<input type="hidden" name="{f}" value="{escape(str(params[f]), quote=True)}">' for f in FIELDS if params.get(f))
    scopes = "".join(f'<label><input type="checkbox" name="allow_scope" value="{s}"{" checked" if s in wanted else ""}><span>{escape(text)}</span></label>'
                     for s, text in agents.SCOPES.items())
    listed = "".join(f'<label><input type="checkbox" name="allow_project" value="{p["id"]}"><span>{escape(p["name"])}</span></label>'
                     for p in projects.list_projects()) or "<p class='muted'>You have no projects.</p>"
    where = urlsplit(str(params["redirect_uri"])).hostname
    return _page(f"""<h1>Connect “{escape(client['name'])}”?</h1>
<p class="muted">The name is the assistant's own claim. You will be sent back to <strong>{escape(where or '')}</strong>. Continue only if you just
started this connection yourself.</p>
<form method="post" action="/oauth/authorize">{hidden}
<h2>What it may do</h2>{scopes}
<h2>Projects it may use</h2>{listed}
<p class="muted">It can't change settings, limits or your decisions, and it can't spend anything until you give it an allowance in Settings, External assistants.
It stays connected until you remove it there, or until it hasn't been used for 60 days.</p>
<button name="decision" value="allow">Connect</button><button class="plain" name="decision" value="deny">Cancel</button></form>""")


@router.post("/oauth/authorize", include_in_schema=False)
async def decide(request: Request):
    form = await request.form()
    client, problem, error = await _checked(form, request)
    if problem:
        return problem
    if error:
        return _back(form, request, error=error)
    if form.get("decision") != "allow":
        return _back(form, request, error="access_denied")
    scopes = [s for s in agents.SCOPES if s in form.getlist("allow_scope")]
    allowed = [p["id"] for p in projects.list_projects() if p["id"] in form.getlist("allow_project")]
    code = secrets.token_urlsafe(32)
    with _lock:
        data = _load()
        data["codes"].append({
            "hash": _hash(code), "client_id": client["client_id"], "redirect_uri": str(form["redirect_uri"]), "challenge": str(form["code_challenge"]),
            "resource": resource(request), "name": client["name"], "scopes": scopes, "project_ids": allowed, "expires": time.time() + CODE_SECONDS})
        _save(data)
    return _back(form, request, code=code)


# --- Tokens -----------------------------------------------------------------------------------

def _issue(data: Dict[str, Any], grant: Dict[str, Any]) -> JSONResponse:
    access, refresh = ACCESS_PREFIX + secrets.token_urlsafe(32), REFRESH_PREFIX + secrets.token_urlsafe(32)
    if grant.get("refresh_hash"):
        grant["used_refresh"] = [*grant.get("used_refresh", []), grant["refresh_hash"]][-50:]
    grant.update(access_hash=_hash(access), access_expires=time.time() + ACCESS_SECONDS, refresh_hash=_hash(refresh),
                 refresh_expires=time.time() + REFRESH_SECONDS)
    _save(data)
    agent = agents.get(grant["agent_id"]) or {}
    return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS, "refresh_token": refresh,
                         "scope": " ".join([*agent.get("scopes", []), STAY_CONNECTED])},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@router.post("/oauth/token", include_in_schema=False)
async def token(request: Request):
    form = await request.form()
    given, now = {k: str(v) for k, v in form.items()}, time.time()
    if given.get("resource") and given["resource"].rstrip("/") not in (resource(request), issuer(request)):
        return _oauth_error("invalid_target", "This server only issues tokens for its own MCP endpoint.")
    with _lock:
        data = _load()
        if given.get("grant_type") == "authorization_code":
            digest = _hash(given.get("code", ""))
            code = next((c for c in data["codes"] if hmac.compare_digest(c["hash"], digest)), None)
            verifier = base64.urlsafe_b64encode(hashlib.sha256(given.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            if code:
                data["codes"].remove(code)  # one use, right or wrong
                _save(data)
            if (not code or code["expires"] < now or code["client_id"] != given.get("client_id") or code["redirect_uri"] != given.get("redirect_uri")
                    or not hmac.compare_digest(code["challenge"], verifier)):
                return _oauth_error("invalid_grant", "The code is wrong, expired or already used.")
            agent = agents.create(code["name"], {"scopes": code["scopes"], "project_ids": code["project_ids"], "via": "oauth"})
            grant = {"agent_id": agent["id"], "client_id": code["client_id"], "resource": code["resource"]}
            data["grants"].append(grant)
            return _issue(data, grant)
        if given.get("grant_type") == "refresh_token":
            digest = _hash(given.get("refresh_token", ""))
            grant = next((g for g in data["grants"] if g["refresh_hash"] == digest), None)
            replayed = next((g for g in data["grants"] if digest in g.get("used_refresh", [])), None)
            if replayed:  # an old token came back: it may have been stolen, so the whole connection ends
                data["grants"].remove(replayed)
                _save(data)
            agent = agents.get(grant["agent_id"]) if grant else None
            if not grant or grant["client_id"] != given.get("client_id") or grant["refresh_expires"] < now or not agent or not agent["enabled"]:
                return _oauth_error("invalid_grant", "The connection has ended. Connect again.")
            return _issue(data, grant)
    return _oauth_error("unsupported_grant_type", "Use authorization_code or refresh_token.")


@router.post("/oauth/revoke", include_in_schema=False)
async def revoke(request: Request):
    digest = _hash(str((await request.form()).get("token", "")))
    with _lock:
        data = _load()
        data["grants"] = [g for g in data["grants"] if digest not in (g["access_hash"], g["refresh_hash"])]
        _save(data)
    return Response(status_code=200)


def authenticate(authorization: Optional[str], audience: str) -> Optional[Dict[str, Any]]:
    """The assistant behind an access token issued for this endpoint, if the owner still allows it."""
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip().startswith(ACCESS_PREFIX):
        return None
    digest = _hash(value.strip())
    with _lock:
        grant = next((g for g in _load()["grants"] if hmac.compare_digest(g["access_hash"], digest)), None)
    if grant is None or grant["access_expires"] < time.time() or grant["resource"] != audience:
        return None
    return agents.seen(grant["agent_id"])


def forget(agent_id: str) -> None:
    with _lock:
        data = _load()
        data["grants"] = [g for g in data["grants"] if g["agent_id"] != agent_id]
        _save(data)
