"""Test setup: isolated data directory and a known password, set before import."""

import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="council-test-")
os.environ["DATA_DIR"] = os.path.join(_tmp, "conversations")
os.environ["SETTINGS_PATH"] = os.path.join(_tmp, "settings.json")
os.environ["SPENDING_DB_PATH"] = os.path.join(_tmp, "spending.db")
os.environ["COUNCIL_PASSWORD"] = "test-password"
os.environ["SESSION_SECRET"] = "test-secret"
os.environ["OPENROUTER_API_KEY"] = "test-key"
# Small free-space reserve so the suite runs on small CI disks
os.environ["MIN_FREE_DISK_BYTES"] = str(1024 * 1024)
os.environ["RESEARCH_CHECK_PAGES"] = "off"  # no test may open real web pages
os.environ.pop("COUNCIL_MODELS", None)
os.environ.pop("CHAIRMAN_MODEL", None)
for _name in ("GITHUB_TOKEN", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GOOGLE_SERVICE_ACCOUNT_JSON", "PUBLIC_URL", "RENDER_EXTERNAL_URL"):
    os.environ[_name] = ""  # connections of the machine running the tests are never used

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


import asyncio  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import main, models_catalog, settings_store, spending  # noqa: E402
from backend.config import SETTINGS_PATH, SPENDING_DB_PATH, TITLE_MODEL  # noqa: E402

RealAsyncClient = httpx.AsyncClient


def ballot(prompt, best=lambda text: 0, extra=""):
    """A well-formed evaluation of the proposals in a stage 2 prompt, ordered by best(proposal text), lowest first."""
    shown = re.findall(r"^=== (P-\d{3}) ===\n(.*?)(?=\n\n=== )", prompt, re.M | re.S)
    order = sorted(shown, key=lambda item: best(item[1]))
    scores = "\n".join(f"{c} | evidence quality 4 | feasibility 3" for c, _ in order)
    ranking = "\n".join(f"{i}. {c}" for i, (c, _) in enumerate(order, 1))
    return f"Reviewed.\n\nSCORES\n{scores}\n\nCOMPONENTS\n{order[-1][0]} | a small idea | 5 | standalone | worth keeping\n{extra}\nFINAL RANKING\n{ranking}"

PREFERRED = ["openai/gpt-6.3-astra", "anthropic/claude-opus-5.6", "google/gemini-4-neon"]


def catalog_entry(model_id, reasoning=True, prompt="0.000003", completion="0.000015", request="0", efforts=None):
    return {
        **({"reasoning": {"supported_efforts": efforts}} if efforts else {}),
        "id": model_id,
        "name": model_id.split("/")[1].title(),
        "context_length": 200000,
        "created": 1,
        "pricing": {"prompt": prompt, "completion": completion, "request": request},
        "supported_parameters": ["reasoning", "tools"] if reasoning else ["temperature"],
    }


DEFAULT_CATALOG = [catalog_entry(m) for m in PREFERRED] + [
    catalog_entry("x-ai/grok-9", reasoning=False),
    catalog_entry("fail/broken"),
    catalog_entry(TITLE_MODEL, prompt="0.0000001", completion="0.0000004"),
]


def set_catalog(entries):
    models = [models_catalog._normalize(e) for e in entries]
    models_catalog._cache.update(
        models=models, by_id={m["id"]: m for m in models}, fetched_at=time.time(), error=None, failed_at=0.0
    )


def set_catalog_down():
    models_catalog._cache.update(
        models=None, by_id={}, fetched_at=time.time(),
        error="Could not reach OpenRouter model catalog: ConnectError", failed_at=time.time(),
    )


class FakeOpenRouter:
    """
    Mock OpenRouter HTTP API. Per-model behaviour:
    ok (default) | truncated | http403 | no_cost | no_usage | http500 | http400 | timeout | hang | error200
    """

    def __init__(self):
        self.requests = []
        self.behaviour = {}
        # Title calls are tiny; a realistic cost keeps them within their bound
        self.costs = {TITLE_MODEL: 0.00001}
        self.delay = 0.0
        self.balance_ok = True
        self.credits = {"total_credits": 20.0, "total_usage": 7.5}
        # Optional hook: responder(body) -> content string, or None for the default reply
        self.responder = None
        # Optional hook for every other host: web(request) -> httpx.Response
        self.web = None
        self.outside = []
        # Pages the search tool reports for calls that have web search
        self.citations = [{"url": "https://regulator.example/rules", "title": "Rules"}]

    def chat_requests(self, model=None):
        return [r for r in self.requests if model is None or r["model"] == model]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host != "openrouter.ai":  # GitHub, Google and web pages, simulated by the test
            self.outside.append(request)
            return self.web(request) if self.web else httpx.Response(404)
        if path.endswith("/credits"):
            if not self.balance_ok:
                return httpx.Response(403, json={"error": {"message": "forbidden"}})
            return httpx.Response(200, json={"data": self.credits})
        if path.endswith("/key"):
            if not self.balance_ok:
                return httpx.Response(500, json={})
            return httpx.Response(200, json={"data": {"limit": None, "limit_remaining": None, "usage": 7.5}})
        if not path.endswith("/chat/completions"):
            return httpx.Response(404)

        body = json.loads(request.content)
        self.requests.append(body)
        model = body["model"]
        kind = self.behaviour.get(model, "ok")
        if self.delay:
            await asyncio.sleep(self.delay)
        if kind == "hang":
            await asyncio.sleep(3600)
        if kind == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if kind == "http500":
            return httpx.Response(502, json={"error": {"message": "upstream"}})
        if kind == "http403":
            return httpx.Response(403, json={"error": {"message": "Your organization is not approved for this model"}})
        if kind == "http400":
            return httpx.Response(400, json={"error": {"message": "bad request"}})

        prompt = body["messages"][-1]["content"]
        custom = self.responder(body) if self.responder else None
        extra = {}
        if isinstance(custom, dict):  # a whole assistant message, e.g. with tool calls
            custom, extra = custom.get("content") or "", custom
        if custom is not None:
            content = custom
        elif "Title:" in prompt:
            content = "Short Title"
        elif prompt.startswith("You are an independent reviewer"):
            content = ballot(prompt)
        else:
            content = f"answer from {model}"
        usage = {"prompt_tokens": 120, "completion_tokens": 60,
                 "completion_tokens_details": {"reasoning_tokens": 10},
                 "cost": self.costs.get(model, 0.002)}
        if kind == "no_cost":
            usage.pop("cost")
        if kind == "no_usage":
            usage = None
        if kind == "error200":
            return httpx.Response(200, json={"error": {"message": "provider error"}, "usage": usage})
        payload = {"id": "gen-123", "choices": [{"message": {"content": content}}]}
        payload["choices"][0]["message"].update({k: v for k, v in extra.items() if k != "content"})
        if any(t["type"] != "function" for t in body.get("tools") or []):
            payload["choices"][0]["message"]["annotations"] = [
                {"type": "url_citation", "url_citation": c} for c in self.citations]
            if usage:
                usage["server_tool_use"] = {"web_search_requests": 2}
        if kind == "truncated":
            payload["choices"][0]["finish_reason"] = "length"
        if usage:
            payload["usage"] = usage
        return httpx.Response(200, json=payload)


@pytest.fixture
def provider(monkeypatch):
    fake = FakeOpenRouter()

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake.handle)
        return RealAsyncClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    return fake


def _reset_state():
    for path in (SETTINGS_PATH, SPENDING_DB_PATH, SPENDING_DB_PATH + "-wal", SPENDING_DB_PATH + "-shm"):
        if os.path.exists(path):
            os.remove(path)
    spending._schema_ready = False
    spending._balance_cache.update(value=None, at=0.0)
    spending._balance_lock = asyncio.Lock()
    models_catalog._lock = asyncio.Lock()
    set_catalog(DEFAULT_CATALOG)


@pytest.fixture
def client(provider):
    _reset_state()
    c = TestClient(main.app)
    assert c.post("/login", data={"password": "test-password"}, follow_redirects=False).status_code == 303
    # Most tests are about other things, so they run without reasoning, below
    # the confirmation threshold. The shipped defaults are tested in test_intelligence.py.
    use_plain_council()
    return c


def use_plain_council():
    config = settings_store.get_active_config()
    settings_store.update_config(config["id"], {**config, "reasoning": {}})


def new_conversation(client):
    return client.post("/api/conversations", json={}).json()["id"]


_key_counter = [0]


def new_key():
    _key_counter[0] += 1
    return f"test-key-{time.time_ns()}-{_key_counter[0]}"


def submit(client, conversation_id, content="What should I do?", approve=None, key=None):
    body = {"content": content, "idempotency_key": key or new_key()}
    if approve is not None:
        body["approved_max_usd"] = approve
    return client.post(f"/api/conversations/{conversation_id}/message/stream", json=body)


def events_of(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def set_limits(client, **limits):
    r = client.put("/api/spending/limits", json=limits)
    assert r.status_code == 200, r.text
    return r.json()
