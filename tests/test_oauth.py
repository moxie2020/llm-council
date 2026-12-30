"""OAuth sign-in for external assistants: metadata, consent, PKCE, tokens, revocation."""

import base64
import hashlib
import json
import os
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from backend import agents, config, main, oauth, research
from conftest import new_conversation

BACK = "https://assistant.example/callback"
VERIFIER = "v" * 60
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture(autouse=True)
def _clean():
    for path in (config.AGENTS_PATH, config.OAUTH_PATH):
        if os.path.exists(path):
            os.remove(path)


@pytest.fixture
def anon():
    return TestClient(main.app)


def register(anon, **more):
    return anon.post("/oauth/register", json={"client_name": "Helper", "redirect_uris": [BACK], **more})


def request_of(client_id, **more):
    return {"client_id": client_id, "redirect_uri": BACK, "response_type": "code", "code_challenge": CHALLENGE, "code_challenge_method": "S256",
            "state": "xyz", "scope": "knowledge", "resource": "http://testserver/mcp", **more}


def approve(client, params, **choices):
    r = client.post("/oauth/authorize", data={**params, "decision": "allow", "allow_scope": ["knowledge"], **choices}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}


def exchange(anon, client_id, code, **more):
    return anon.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": client_id, "code": code, "redirect_uri": BACK,
                                           "code_verifier": VERIFIER, **more})


def connect(client, anon, **choices):
    client_id = register(anon).json()["client_id"]
    return client_id, exchange(anon, client_id, approve(client, request_of(client_id), **choices)["code"]).json()


def ping(anon, token, method="ping", **params):
    return anon.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers={"Authorization": f"Bearer {token}"})


def test_discovery_starts_from_the_refusal(client, anon):
    r = anon.post("/mcp", json={})
    assert r.status_code == 401
    url = r.headers["www-authenticate"].split('resource_metadata="')[1].rstrip('"')
    about = anon.get(url).json()
    assert about["resource"] == "http://testserver/mcp"
    meta = anon.get(about["authorization_servers"][0] + "/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"] and meta["client_id_metadata_document_supported"]
    assert meta["authorization_response_iss_parameter_supported"]


def test_whole_sign_in(client, anon):
    client_id, tokens = connect(client, anon)
    assert ping(anon, tokens["access_token"]).status_code == 200
    agent = client.get("/api/agents").json()["agents"][0]
    assert (agent["name"], agent["scopes"], agent["project_ids"]) == ("Helper", ["knowledge"], [])
    assert agent["per_request_usd"] == agent["daily_usd"] == agent["monthly_usd"] == 0  # connected, but can't spend
    stored = open(config.OAUTH_PATH).read()
    assert tokens["access_token"] not in stored and tokens["refresh_token"] not in stored
    # The token opens nothing but the assistants' endpoint
    assert anon.get("/api/settings", headers={"Authorization": f"Bearer {tokens['access_token']}"}).status_code == 401


def test_consent_needs_the_owner_and_returns_after_login(client, anon):
    params = request_of(register(anon).json()["client_id"])
    r = anon.get("/oauth/authorize", params=params, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    page = anon.get(r.headers["location"])
    assert 'name="next"' in page.text
    target = parse_qs(urlsplit(r.headers["location"]).query)["next"][0]
    r = anon.post("/login", data={"password": "test-password", "next": target}, follow_redirects=False)
    assert r.headers["location"] == target
    shown = anon.get(target)
    assert "assistant.example" in shown.text and shown.headers["x-frame-options"] == "DENY"
    # A login never returns anywhere else
    for bad in ("https://evil.example/", "//evil.example", "/oauth/authorize\\evil?", "/api/backups/download"):
        assert client.post("/login", data={"password": "test-password", "next": bad}, follow_redirects=False).headers["location"] == "/"


def test_consent_cannot_be_submitted_without_login_or_from_another_site(client, anon):
    params = {**request_of(register(anon).json()["client_id"]), "decision": "allow"}
    assert "code=" not in anon.post("/oauth/authorize", data=params, follow_redirects=False).headers.get("location", "")
    assert client.post("/oauth/authorize", data=params, headers={"Origin": "https://evil.example"}, follow_redirects=False).status_code == 403


@pytest.mark.parametrize("change", [{"redirect_uri": "https://evil.example/"}, {"client_id": "client_unknown"}])
def test_unchecked_return_addresses_are_never_followed(client, anon, change):
    r = client.get("/oauth/authorize", params={**request_of(register(anon).json()["client_id"]), **change}, follow_redirects=False)
    assert r.status_code == 400 and "location" not in r.headers


@pytest.mark.parametrize("change, error", [
    ({"code_challenge_method": "plain"}, "invalid_request"), ({"response_type": "token"}, "unsupported_response_type"),
    ({"resource": "https://other.example/mcp"}, "invalid_target")])
def test_weak_requests_are_refused(client, anon, change, error):
    r = client.get("/oauth/authorize", params=request_of(register(anon).json()["client_id"], **change), follow_redirects=False)
    assert parse_qs(urlsplit(r.headers["location"]).query)["error"] == [error]


def test_denial_state_and_issuer(client, anon):
    params = request_of(register(anon).json()["client_id"])
    back = client.post("/oauth/authorize", data={**params, "decision": "deny"}, follow_redirects=False).headers["location"]
    q = parse_qs(urlsplit(back).query)
    assert back.startswith(BACK) and q["error"] == ["access_denied"] and q["state"] == ["xyz"] and q["iss"] == ["http://testserver"]


def test_codes_work_once_and_only_with_their_verifier(client, anon):
    client_id = register(anon).json()["client_id"]
    code = approve(client, request_of(client_id))["code"]
    assert exchange(anon, client_id, code, code_verifier="w" * 60).status_code == 400
    assert exchange(anon, client_id, code).status_code == 400  # a failed attempt uses it up
    code = approve(client, request_of(client_id))["code"]
    assert exchange(anon, client_id, code).status_code == 200
    assert exchange(anon, client_id, code).status_code == 400
    assert len(agents.list_agents()) == 1


def test_refresh_rotates_and_a_replayed_token_ends_the_connection(client, anon):
    client_id, first = connect(client, anon)
    refresh = lambda t: anon.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": t})
    second = refresh(first["refresh_token"]).json()
    assert ping(anon, second["access_token"]).status_code == 200 and ping(anon, first["access_token"]).status_code == 401
    assert refresh(first["refresh_token"]).status_code == 400
    assert ping(anon, second["access_token"]).status_code == 401


def test_expiry_revocation_and_removal(client, anon, monkeypatch):
    _, tokens = connect(client, anon)
    now = oauth.time.time()
    monkeypatch.setattr(oauth.time, "time", lambda: now + 3700)
    assert ping(anon, tokens["access_token"]).status_code == 401
    monkeypatch.undo()
    anon.post("/oauth/revoke", data={"token": tokens["access_token"]})
    assert ping(anon, tokens["access_token"]).status_code == 401
    _, tokens = connect(client, anon)
    agent = client.get("/api/agents").json()["agents"][-1]
    client.patch(f"/api/agents/{agent['id']}", json={"enabled": False})
    assert ping(anon, tokens["access_token"]).status_code == 401
    client.delete(f"/api/agents/{agent['id']}")
    assert json.load(open(config.OAUTH_PATH))["grants"] == []


def test_registration_limits(client, anon):
    assert register(anon, redirect_uris=["http://assistant.example/x"]).status_code == 400
    assert register(anon, redirect_uris=["javascript:alert(1)"]).status_code == 400
    assert register(anon, token_endpoint_auth_method="client_secret_basic").status_code == 400
    assert register(anon, redirect_uris=["http://127.0.0.1:5000/cb"]).status_code == 201


def test_client_named_by_its_metadata_document(client, monkeypatch):
    address = "https://assistant.example/client.json"

    async def fetch(url):
        return 200, json.dumps({"client_id": address if url == address else "other", "client_name": "<b>Cloud helper</b>", "redirect_uris": [BACK]})
    monkeypatch.setattr(research, "_fetch_page", fetch)
    page = client.get("/oauth/authorize", params=request_of(address))
    assert page.status_code == 200 and "&lt;b&gt;Cloud helper" in page.text and "<b>Cloud" not in page.text
    assert client.get("/oauth/authorize", params=request_of("https://assistant.example/else.json")).status_code == 400


def test_projects_are_granted_one_by_one(client, anon):
    mine, other = (client.post("/api/projects", json={"name": n}).json()["id"] for n in ("Mine", "Other"))
    _, tokens = connect(client, anon, allow_project=[mine, "not-a-project"])
    assert agents.list_agents()[0]["project_ids"] == [mine]
    listed = ping(anon, tokens["access_token"], "tools/call", name="council_status", arguments={}).json()["result"]["content"][0]["text"]
    assert mine in listed and other not in listed
    assert new_conversation(client)


def test_registrations_cannot_be_used_up(client, anon, monkeypatch):
    client_id, _ = connect(client, anon)
    monkeypatch.setattr(oauth, "MAX_CLIENTS", 5)
    oauth._registrations.clear()
    for n in range(12):  # anyone can register, from many addresses
        assert anon.post("/oauth/register", json={"redirect_uris": [BACK]}, headers={"X-Forwarded-For": f"203.0.113.{n}"}).status_code == 201
    stored = json.load(open(config.OAUTH_PATH))["clients"]
    assert len(stored) == 5 and client_id in {c["client_id"] for c in stored}  # never one the owner approved
    newest = register(anon).json()["client_id"]
    assert client.get("/oauth/authorize", params=request_of(newest)).status_code == 200


def test_registrations_from_one_address_are_limited(anon, monkeypatch):
    monkeypatch.setattr(oauth, "MAX_REGISTRATIONS_PER_HOUR", 2)
    oauth._registrations.clear()
    assert [register(anon).status_code for _ in range(3)] == [201, 201, 429]
    oauth._registrations.clear()


@pytest.mark.parametrize("body", [b"[]", b'"text"', b"null", b'{"client_id": "https://assistant.example/about.json"}', b"not json"])
def test_a_malformed_description_is_refused(client, monkeypatch, body):
    async def fetch(url):
        return 200, body
    monkeypatch.setattr(research, "_fetch_page", fetch)
    r = client.get("/oauth/authorize", params=request_of("https://assistant.example/about.json"), follow_redirects=False)
    assert r.status_code == 400 and "location" not in r.headers


def test_assistants_are_told_that_they_can_stay_connected(client, anon):
    assert "offline_access" in anon.get("/.well-known/oauth-authorization-server").json()["scopes_supported"]
    assert "offline_access" not in anon.get("/.well-known/oauth-protected-resource/mcp").json()["scopes_supported"]
    client_id = register(anon).json()["client_id"]
    tokens = exchange(anon, client_id, approve(client, request_of(client_id, scope="knowledge offline_access"))["code"]).json()
    assert tokens["refresh_token"] and tokens["scope"].split() == ["knowledge", "offline_access"]
    assert client.get("/api/agents").json()["agents"][0]["scopes"] == ["knowledge"]  # it permits nothing by itself
