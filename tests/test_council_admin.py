"""Tests for council administration, model validation and authentication."""

import json
import os

from fastapi.testclient import TestClient

from backend import main, models_catalog, council
from backend.config import SETTINGS_PATH

from conftest import (
    PREFERRED, catalog_entry, set_catalog, set_catalog_down, new_conversation, submit, events_of,
    DEFAULT_CATALOG,
)


# ---- Authentication ----------------------------------------------------------

def test_admin_and_spending_endpoints_require_login():
    anon = TestClient(main.app)
    for method, path in [
        ("get", "/api/settings"), ("get", "/api/models"), ("post", "/api/configs"),
        ("put", "/api/settings/ui"), ("get", "/api/spending"), ("put", "/api/spending/limits"),
        ("get", "/api/spending/balance"),
        ("post", "/api/conversations/00000000-0000-0000-0000-000000000000/estimate"),
    ]:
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
    assert grok["pricing"]["prompt"] == 3.0
    assert grok["pricing"]["completion"] == 15.0
    assert grok["supports_reasoning"] is False


def test_variable_pricing_is_not_shown_as_a_number():
    assert models_catalog._per_million("-1") is None
    assert models_catalog._per_million("0") == 0.0


def test_failed_fetch_is_not_retried_immediately(client, monkeypatch):
    set_catalog_down()

    class Boom:
        def __init__(self, *a, **k):
            raise AssertionError("catalog fetch should not be retried yet")

    monkeypatch.setattr(models_catalog.httpx, "AsyncClient", Boom)
    data = client.get("/api/models").json()
    assert data["available"] is False and data["error"]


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

    with open(SETTINGS_PATH) as f:
        assert json.load(f)["active_config_id"] == new_id

    settings = client.delete(f"/api/configs/{new_id}").json()
    assert len(settings["configs"]) == 1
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

def activate(client, **config):
    created = client.post("/api/configs", json=config)
    assert created.status_code == 200, created.text
    cid = created.json()["config"]["id"]
    client.post(f"/api/configs/{cid}/activate")
    return created.json()["config"]


def test_run_uses_exactly_the_active_council_with_reasoning_and_caps(client, provider):
    activate(client, name="Run", council_models=["anthropic/claude-opus-5.5", "google/gemini-4-argon"],
             chairman_model="openai/gpt-6.3-astra", reasoning={"openai/gpt-6.3-astra": "high"})

    conv_id = new_conversation(client)
    events = events_of(submit(client, conv_id, approve=10))
    types = [e["type"] for e in events]
    assert types[0] == "council" and "complete" in types and types[-1] == "complete"

    council_calls = [r for r in provider.requests if "Title:" not in r["messages"][-1]["content"]]
    assert {r["model"] for r in council_calls} == {
        "anthropic/claude-opus-5.5", "google/gemini-4-argon", "openai/gpt-6.3-astra"}
    chair = provider.chat_requests("openai/gpt-6.3-astra")
    assert len(chair) == 1
    assert chair[0]["reasoning"] == {"effort": "high"}
    assert chair[0]["max_tokens"] == 4096 + 16384  # stage-3 cap + high reasoning allowance
    member = provider.chat_requests("google/gemini-4-argon")
    assert all("reasoning" not in r for r in member)
    assert sorted(r["max_tokens"] for r in member) == [2048, 4096]  # stage 2, stage 1
    # Every request carries an output cap and asks for usage accounting
    assert all(r["max_tokens"] > 0 and r["usage"] == {"include": True} for r in provider.requests)

    stage3 = next(e for e in events if e["type"] == "stage3_complete")
    assert stage3["data"]["model"] == "openai/gpt-6.3-astra"

    saved = client.get(f"/api/conversations/{conv_id}").json()
    assert saved["messages"][-1]["council"]["config_name"] == "Run"
    assert saved["messages"][-1]["council"]["run_id"] == saved["costs"][0]["run_id"]


def test_run_refuses_when_a_model_is_unavailable(client, provider):
    set_catalog([e for e in DEFAULT_CATALOG if e["id"] != "anthropic/claude-opus-5.5"])
    conv_id = new_conversation(client)
    r = submit(client, conv_id)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "model_unavailable"
    assert "anthropic/claude-opus-5.5" in detail["message"] and "No substitute" in detail["message"]
    assert provider.requests == []
    conv = client.get(f"/api/conversations/{conv_id}").json()
    assert conv["messages"] == [] and conv["costs"] == []


def test_failed_member_is_reported_not_replaced(client, provider):
    activate(client, name="Flaky", council_models=["fail/broken", "google/gemini-4-argon"],
             chairman_model="google/gemini-4-argon")
    provider.behaviour["fail/broken"] = "http500"
    events = events_of(submit(client, new_conversation(client)))
    stage1 = next(e for e in events if e["type"] == "stage1_complete")
    assert stage1["failed_models"] == ["fail/broken"]
    assert [r["model"] for r in stage1["data"]] == ["google/gemini-4-argon"]
    council_models = {r["model"] for r in provider.requests if "Title:" not in r["messages"][-1]["content"]}
    assert council_models == {"fail/broken", "google/gemini-4-argon"}


def test_run_blocked_when_price_list_unreachable(client, provider):
    set_catalog_down()
    r = submit(client, new_conversation(client))
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "no_cost_bound"
    assert provider.requests == []


def test_non_streaming_endpoint_also_refuses_unavailable_models(client, provider):
    set_catalog([catalog_entry("openai/gpt-6.3-astra")])
    r = client.post(f"/api/conversations/{new_conversation(client)}/message",
                    json={"content": "hi", "idempotency_key": "nonstream-key-1"})
    assert r.status_code == 409
    assert provider.requests == []


def test_non_streaming_endpoint_runs_and_reports_cost(client, provider):
    r = client.post(f"/api/conversations/{new_conversation(client)}/message",
                    json={"content": "hi", "idempotency_key": "nonstream-key-2"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["stage3"]["model"] == "openai/gpt-6.3-astra"
    assert data["metadata"]["cost"]["status"] == "completed"
    assert data["metadata"]["cost"]["totals"]["confirmed"] > 0


def test_ranking_parser_unchanged():
    text = "Analysis...\n\nFINAL RANKING:\n1. Response C\n2. Response A\n3. Response B"
    assert council.parse_ranking_from_text(text) == ["Response C", "Response A", "Response B"]


def test_invalid_conversation_id_is_rejected(client):
    assert client.get("/api/conversations/..%2F..%2Fsettings").status_code == 404
    assert client.get("/api/conversations/not-a-uuid").status_code == 404
