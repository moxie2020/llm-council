"""Configuration for the LLM Council.

Every setting can be overridden with an environment variable, so the council
can be reconfigured from the Render dashboard without editing code.
"""

import os
from dotenv import load_dotenv

load_dotenv()


def _env_list(name: str, default: list[str]) -> list[str]:
    """Read a comma-separated list from the environment, falling back to default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


# OpenRouter API key
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

# Council members - list of OpenRouter model identifiers.
# These seed the first saved council configuration; after that, the council is
# managed from the in-app Settings screen (stored in SETTINGS_PATH).
# Override the seed with COUNCIL_MODELS="vendor/model-a,vendor/model-b,..."
COUNCIL_MODELS = _env_list("COUNCIL_MODELS", [
    "openai/gpt-6.3-astra",
    "anthropic/claude-opus-5.6",
    "google/gemini-4-neon",
])

# Chairman model - synthesizes final response
CHAIRMAN_MODEL = os.getenv("CHAIRMAN_MODEL", "").strip() or "openai/gpt-6.3-astra"

# Preferred model per kind of work, used by automatic routing. Editable in the
# app (Settings > Specialists) and per project; never a restriction.
DEFAULT_SPECIALISTS = {
    "research": os.getenv("RESEARCH_MODEL", "").strip() or "google/gemini-4-neon",
    "engineering": os.getenv("ENGINEERING_MODEL", "").strip() or "anthropic/claude-opus-5.6",
    "strategy": os.getenv("STRATEGY_MODEL", "").strip() or CHAIRMAN_MODEL,
}

# Maximum council size. Stage 2 labels answers A-Z, so this can't exceed 26.
MAX_COUNCIL_SIZE = 16


def base_model(member: str) -> str:
    """
    The OpenRouter model ID behind a council member. A second or later seat for
    the same model is written "vendor/model#2", "#3", ...; everything in a
    deliberation is keyed by the member, and only calls, prices and
    availability checks use the bare model ID.
    """
    return member.split("#", 1)[0]


def seat_members(models: list[str]) -> list[str]:
    """Give repeated models distinct member keys: [a, a, b] -> [a, a#2, b]."""
    taken: set = set()
    out = []
    for m in models:
        base, key, n = base_model(m), m, 1
        while key in taken:
            n += 1
            key = f"{base}#{n}"
        taken.add(key)
        out.append(key)
    return out

# Cheap, fast model used to title conversations
TITLE_MODEL = os.getenv("TITLE_MODEL", "").strip() or "google/gemini-2.5-flash"

# Model that passes a search query to the web search tool when a council member
# looks something up. It writes nothing anyone reads: the results themselves go
# to the member. Its price is part of every estimate.
SEARCH_MODEL = os.getenv("SEARCH_MODEL", "").strip() or TITLE_MODEL

# OpenRouter API endpoints
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
# Read-only balance endpoints (never used to purchase anything)
OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
# Read-only record of one request, used to settle calls whose outcome was unknown
OPENROUTER_GENERATION_URL = "https://openrouter.ai/api/v1/generation"

# "deny" sends requests only to providers that say they don't keep or train on
# prompts; a model without such a provider then refuses to run. Empty: the
# privacy settings of the OpenRouter account decide.
OPENROUTER_DATA_COLLECTION = os.getenv("OPENROUTER_DATA_COLLECTION", "").strip().lower()

# Tell OpenRouter not to use a provider that charges more than the price list
# the estimate was made with. Only turn off if it refuses requests for that reason.
OPENROUTER_PRICE_CEILING = os.getenv("OPENROUTER_PRICE_CEILING", "true").strip().lower() not in ("0", "false", "no", "off")

# How long the model catalog is cached, in seconds
MODEL_CATALOG_TTL = int(os.getenv("MODEL_CATALOG_TTL", "900"))

# Data directory for conversation storage (point at a persistent disk in production)
DATA_DIR = os.getenv("DATA_DIR", "").strip() or "data/conversations"

# Saved council configurations and UI preferences (next to DATA_DIR by default,
# so it lives on the same persistent disk)
SETTINGS_PATH = os.getenv("SETTINGS_PATH", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "settings.json"
)

# Spending ledger (SQLite, on the same persistent disk as the conversations)
SPENDING_DB_PATH = os.getenv("SPENDING_DB_PATH", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "spending.db"
)

# Project workspaces: original documents, instructions and knowledge entries
PROJECTS_DIR = os.getenv("PROJECTS_DIR", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "projects"
)

# Local full-text search index (SQLite FTS5). Derived data: rebuilt from the
# files above if missing, so it never holds the only copy of anything.
KNOWLEDGE_DB_PATH = os.getenv("KNOWLEDGE_DB_PATH", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "knowledge.db"
)

# Web research records: reports, claims, sources and their checks
RESEARCH_DIR = os.getenv("RESEARCH_DIR", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "research"
)

# Access tokens of external assistants (only hashes are stored). Kept out of
# backups on purpose: restoring old data must never revive a revoked token.
AGENTS_PATH = os.getenv("AGENTS_PATH", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(DATA_DIR)), "agents.json"
)

_DATA_ROOT = os.path.dirname(os.path.abspath(DATA_DIR))

# Evidence packets: exactly what each run was given and what its models looked up
PACKETS_DIR = os.getenv("PACKETS_DIR", "").strip() or os.path.join(_DATA_ROOT, "packets")
# Progress of runs, so an interrupted one can be finished without paying twice
CHECKPOINTS_DIR = os.getenv("CHECKPOINTS_DIR", "").strip() or os.path.join(_DATA_ROOT, "checkpoints")
# Repository snapshots, one per commit. Derived: fetched again when missing.
REPO_CACHE_DIR = os.getenv("REPO_CACHE_DIR", "").strip() or os.path.join(_DATA_ROOT, "repo-cache")
# Sign-ins of assistants that connect with OAuth (hashes only; never backed up)
OAUTH_PATH = os.getenv("OAUTH_PATH", "").strip() or os.path.join(_DATA_ROOT, "oauth.json")

# Address the app is reached at, for OAuth metadata. Render sets its own variable.
PUBLIC_URL = (os.getenv("PUBLIC_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip()).rstrip("/")

# --- Read-only connections (all optional) ---------------------------------
# GitHub: a GitHub App (preferred: the owner picks repositories on github.com)
# or a fine-grained token with read-only Contents and Pull requests access.
GITHUB_APP_ID = os.getenv("GITHUB_APP_ID", "").strip()
GITHUB_APP_PRIVATE_KEY = os.getenv("GITHUB_APP_PRIVATE_KEY", "").replace("\\n", "\n").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
# Google Drive: a service account's JSON key. It sees only what is shared with its address.
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
MAX_REPO_BYTES = int(os.getenv("MAX_REPO_BYTES", str(150 * 1024 * 1024)))

# Web search runs through OpenRouter's search tool with this engine named
# explicitly, so its price is known. The bound is the highest published price
# for any search type of that engine; actual charges are normally lower.
WEB_SEARCH_ENGINE = os.getenv("WEB_SEARCH_ENGINE", "").strip() or "exa"
WEB_SEARCH_MAX_PRICE_USD = float(os.getenv("WEB_SEARCH_MAX_PRICE_USD", "0.015"))

# Open cited web pages to confirm quotes (no model, no cost)
RESEARCH_CHECK_PAGES = os.getenv("RESEARCH_CHECK_PAGES", "on").strip().lower() not in ("off", "0", "false", "no")

# Largest document accepted for import (bytes). Uploads are streamed to disk
# in small chunks, so this bounds disk use, not memory.
MAX_DOCUMENT_BYTES = int(os.getenv("MAX_DOCUMENT_BYTES", str(100 * 1024 * 1024)))

# An import is refused if it would leave less than this much free space on
# the data disk (protects the conversation, settings and spending files).
MIN_FREE_DISK_BYTES = int(os.getenv("MIN_FREE_DISK_BYTES", str(128 * 1024 * 1024)))

# JSON files up to this size are fully parsed to check they are valid JSON
# and split per message for search. Larger JSON files are still stored
# verbatim but are searched as plain text and marked as not validated.
MAX_JSON_PARSE_BYTES = int(os.getenv("MAX_JSON_PARSE_BYTES", str(16 * 1024 * 1024)))

# --- Access control -------------------------------------------------------

# Password required to use the app. If unset, every login is refused (fail closed).
COUNCIL_PASSWORD = os.getenv("COUNCIL_PASSWORD", "")

# Secret used to sign session cookies. If unset, a random one is generated at
# startup, which means everyone is logged out whenever the server restarts.
SESSION_SECRET = os.getenv("SESSION_SECRET", "")

# How long a login lasts, in days
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "30"))

# Extra CORS origins (comma-separated). Not needed in production, where the
# frontend is served from the same origin as the API.
CORS_ORIGINS = _env_list("CORS_ORIGINS", ["http://localhost:5173", "http://localhost:3000"])

# Directory holding the built frontend (served by FastAPI in production)
FRONTEND_DIST = os.getenv("FRONTEND_DIST", "").strip() or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist"
)
