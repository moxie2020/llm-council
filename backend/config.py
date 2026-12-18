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
    "anthropic/claude-opus-5.5",
    "google/gemini-4-argon",
])

# Chairman model - synthesizes final response
CHAIRMAN_MODEL = os.getenv("CHAIRMAN_MODEL", "").strip() or "openai/gpt-6.3-astra"

# Maximum council size (Stage 2 labels responses A, B, C, ...)
MAX_COUNCIL_SIZE = 8

# Cheap, fast model used to title conversations
TITLE_MODEL = os.getenv("TITLE_MODEL", "").strip() or "google/gemini-2.5-flash"

# OpenRouter API endpoints
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
# Read-only balance endpoints (never used to purchase anything)
OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"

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
