"""Tests for council administration, model validation and authentication."""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from backend import main, models_catalog, settings_store, council, openrouter
from backend.config import SETTINGS_PATH

PREFERRED = ["openai/gpt-6.3-astra", "anthropic/claude-opus-5.5", "google/gemini-4-argon"]


def catalog_entry(model_id, reasoning=True, prompt="0.000003", completion="0.000015"):
    return {
        "id": model_id,
        "name": model_id.split("/")[1].title(),
        "context_length": 200000,
        "created": 1,
        "pricing": {"prompt": prompt, "completion": completion},
        "supported_parameters": ["reasoning"] if reasoning else ["temperature"],
    }


def set_catalog(entries):
    models = [models_catalog._normalize(e) for e in entries]
    models_catalog._cache.update(
        models=models, by_id={m["id"]: m for m in models}, fetched_at=time.time(), error=None, failed_at=0.0
    )


def set_catalog_down():
    models_catalog._cache.update(models=None, by_id={}, fetched_at=time.time(), error="Could not reach OpenRouter model catalog: ConnectError",
        failed_at=time.time())


@pytest.fixture
def calls(monkeypatch):
    """Replace OpenRouter chat calls with a recorder; 'fail/*' models return None."""
    recorded = []

    async def fake_query_model(model, messages, timeout=120.0, reasoning=None):
        recorded.append({"model": model, "reasoning": reasoning, "prompt": messages[-1]["content"]})
        if model.startswith("fail/"):
            return None
        if "FINAL RANKING" in messages[-1]["content"]:
            return {"content": "Fine.\n\nFINAL RANKING:\n1. Response A\n2. Response B"}
        return {"content": f"answer from {model}"}

    monkeypatch.setattr(openrouter, "query_model", fake_query_model)
    monkeypatch.setattr(council, "query_model", fake_query_model)
    return recorded


@pytest.fixture
def client():
    if os.path.exists(SETTINGS_PATH):
        os.remove(SETTINGS_PATH)
    set_catalog([catalog_entry(m) for m in PREFERRED] + [
        catalog_entry("x-ai/grok-9", reasoning=False),
        catalog_entry("fail/broken"),
    ])
    c = TestClient(main.app)
    assert c.post("/login", data={"password": "test-password"}, follow_redirects=False).status_code == 303
    return c


def stream_events(client, conversation_id, content="What should I do?"):
    r = client.post(f"/api/conversations/{conversation_id}/message/stream", json={"content": content})
    assert r.status_code == 200
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def new_conversation(client):
    return client.post("/api/conversations", json={}).json()["id"]


# ---- Authentication ----------------------------------------------------------

def test_admin_endpoints_require_login():
    anon = TestClient(main.app)
    for method, path in [("get", "/api/settings"), ("get", "/api/models"), ("post", "/api/configs"),
                         ("put", "/api/settings/ui")]:
        assert getattr(anon, method)(path).status_code == 401


# ---- Defaults ------------------------------------------------------------------

def test_seeded_with_preferred_models_and_chairman(client):
    settings = client.get("/api/settings").json()
    active = next(c for c in settings["configs"] if c["id"] == settings["active_config_id"])
    assert active["council_models"] == PREFERRED
    assert active["chairman_model"] == "openai/gpt-6.3-astra"
    assert os.path.exists(SETTINGS_PATH)


# ---- Catalog -------------------------------------------------------------------

def test_catalog_pricing_is_per_million_tokens(client):
    data = client.get("/api/models").json()
    grok = next(m for m in data["models"] if m["id"] == "x-ai/grok-9")
    assert grok["pricing"] == {"prompt": 3.0, "completion": 15.0}
    assert grok["supports_reasoning"] is False


def test_failed_fetch_is_not_retried_immediately(client, monkeypatch):
    set_catalog_down()

    class Boom:
        def __init__(self, *a, **k):
            raise AssertionError("catalog fetch should not be retried yet")

    monkeypatch.setattr(models_catalog.httpx, "AsyncClient", Boom)
    data = client.get("/api/models").json()
    assert data["available"] is False and data["error"]


def test_variable_pricing_is_not_shown_as_a_number():
    assert models_catalog._per_million("-1") is None
    assert models_catalog._per_million("0") == 0.0


# ---- Saving configurations -----------------------------------------------------

def test_save_rejects_unavailable_models_without_substituting(client):
    before = client.get("/api/settings").json()
    r = client.post("/api/configs", json={
        "name": "Bad", "council_models": ["openai/gpt-6.3-astra", "made-up/model"],
        "chairman_model": "also/missing", "reasoning": {},
    })
    assert r.status_code == 422
    assert set(r.json()["detail"]["missing"]) == {"made-up/model", "also/missing"}
    assert client.get("/api/settings").json() == before


def test_save_rejects_reasoning_on_unsupported_model(client):
    r = client.post("/api/configs", json={
        "name": "X", "council_models": ["x-ai/grok-9"], "chairman_model": "x-ai/grok-9",
        "reasoning": {"x-ai/grok-9": "high"},
    })
    assert r.status_code == 422


def test_save_rejects_duplicates_and_stray_reasoning(client):
    dup = client.post("/api/configs", json={
        "name": "D", "council_models": ["x-ai/grok-9", "x-ai/grok-9"], "chairman_model": "x-ai/grok-9",
    })
    assert dup.status_code == 422
    stray = client.post("/api/configs", json={
        "name": "S", "council_models": ["x-ai/grok-9"], "chairman_model": "x-ai/grok-9",
        "reasoning": {"anthropic/claude-opus-5.5": "low"},
    })
    assert stray.status_code == 422


def test_multiple_configs_save_activate_and_delete(client):
    created = client.post("/api/configs", json={
        "name": "Lean", "council_models": ["x-ai/grok-9", "google/gemini-4-argon"],
        "chairman_model": "anthropic/claude-opus-5.5", "reasoning": {"anthropic/claude-opus-5.5": "high"},
    })
    assert created.status_code == 200, created.text
    new_id = created.json()["config"]["id"]
    settings = client.post(f"/api/configs/{new_id}/activate").json()
    assert settings["active_config_id"] == new_id
    assert len(settings["configs"]) == 2

    # Persisted to disk
    with open(SETTINGS_PATH) as f:
        assert json.load(f)["active_config_id"] == new_id

    settings = client.delete(f"/api/configs/{new_id}").json()
    assert len(settings["configs"]) == 1
    assert settings["active_config_id"] == settings["configs"][0]["id"]
    # The last configuration can't be deleted
    assert client.delete(f"/api/configs/{settings['configs'][0]['id']}").status_code == 400


def test_save_allowed_but_flagged_when_catalog_unreachable(client):
    set_catalog_down()
    r = client.post("/api/configs", json={
        "name": "Offline", "council_models": ["some/model"], "chairman_model": "some/model",
    })
    assert r.status_code == 200
    assert "could not be verified" in r.json()["warning"]


def test_ui_preferences_persist(client):
    assert client.put("/api/settings/ui", json={"theme": "dark"}).json()["theme"] == "dark"
    assert client.get("/api/settings").json()["ui"]["theme"] == "dark"
    assert client.put("/api/settings/ui", json={"theme": "neon"}).status_code == 422


# ---- Running the council -------------------------------------------------------

def test_run_uses_exactly_the_active_council_with_reasoning(client, calls):
    created = client.post("/api/configs", json={
        "name": "Run", "council_models": ["anthropic/claude-opus-5.5", "google/gemini-4-argon"],
        "chairman_model": "openai/gpt-6.3-astra", "reasoning": {"openai/gpt-6.3-astra": "high"},
    }).json()["config"]
    client.post(f"/api/configs/{created['id']}/activate")

    conv_id = new_conversation(client)
    events = stream_events(client, conv_id)
    types = [e["type"] for e in events]
    assert types[0] == "council" and types[-1] == "complete"

    stage_models = {c["model"] for c in calls if "Title:" not in c["prompt"]}
    assert stage_models == {"anthropic/claude-opus-5.5", "google/gemini-4-argon", "openai/gpt-6.3-astra"}
    chair_calls = [c for c in calls if c["model"] == "openai/gpt-6.3-astra"]
    assert chair_calls and all(c["reasoning"] == {"effort": "high"} for c in chair_calls)
    member_calls = [c for c in calls if c["model"] == "google/gemini-4-argon"]
    assert all(c["reasoning"] is None for c in member_calls)

    stage3 = next(e for e in events if e["type"] == "stage3_complete")
    assert stage3["data"]["model"] == "openai/gpt-6.3-astra"

    saved = client.get(f"/api/conversations/{conv_id}").json()["messages"][-1]
    assert saved["council"]["config_name"] == "Run"
    assert saved["council"]["chairman_model"] == "openai/gpt-6.3-astra"


def test_run_refuses_when_a_model_is_unavailable(client, calls):
    # Default config uses the preferred models; drop one from the catalog
    set_catalog([catalog_entry("openai/gpt-6.3-astra"), catalog_entry("google/gemini-4-argon")])
    conv_id = new_conversation(client)
    events = stream_events(client, conv_id)
    assert [e["type"] for e in events] == ["error"]
    assert "anthropic/claude-opus-5.5" in events[0]["message"]
    assert "No substitute" in events[0]["message"]
    assert calls == []
    assert client.get(f"/api/conversations/{conv_id}").json()["messages"] == []


def test_failed_member_is_reported_not_replaced(client, calls):
    created = client.post("/api/configs", json={
        "name": "Flaky", "council_models": ["fail/broken", "google/gemini-4-argon"],
        "chairman_model": "google/gemini-4-argon",
    }).json()["config"]
    client.post(f"/api/configs/{created['id']}/activate")
    events = stream_events(client, new_conversation(client))
    stage1 = next(e for e in events if e["type"] == "stage1_complete")
    assert stage1["failed_models"] == ["fail/broken"]
    assert [r["model"] for r in stage1["data"]] == ["google/gemini-4-argon"]
    assert {c["model"] for c in calls if "Title:" not in c["prompt"]} == {"fail/broken", "google/gemini-4-argon"}


def test_run_proceeds_with_warning_when_catalog_unreachable(client, calls):
    set_catalog_down()
    events = stream_events(client, new_conversation(client))
    assert events[0]["type"] == "council"
    assert "could not be verified" in events[0]["warning"]
    assert events[-1]["type"] == "complete"


def test_non_streaming_endpoint_also_refuses_unavailable_models(client, calls):
    set_catalog([catalog_entry("openai/gpt-6.3-astra")])
    r = client.post(f"/api/conversations/{new_conversation(client)}/message", json={"content": "hi"})
    assert r.status_code == 409
    assert calls == []


def test_ranking_parser_unchanged():
    text = "Analysis...\n\nFINAL RANKING:\n1. Response C\n2. Response A\n3. Response B"
    assert council.parse_ranking_from_text(text) == ["Response C", "Response A", "Response B"]


def test_invalid_conversation_id_is_rejected(client):
    assert client.get("/api/conversations/..%2F..%2Fsettings").status_code == 404
    assert client.get("/api/conversations/not-a-uuid").status_code == 404
