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

# Council members - list of OpenRouter model identifiers
# Override with COUNCIL_MODELS="vendor/model-a,vendor/model-b,..."
COUNCIL_MODELS = _env_list("COUNCIL_MODELS", [
    "openai/gpt-5.1",
    "google/gemini-3-pro-preview",
    "anthropic/claude-sonnet-4.5",
    "x-ai/grok-4",
])

# Chairman model - synthesizes final response
CHAIRMAN_MODEL = os.getenv("CHAIRMAN_MODEL", "").strip() or "google/gemini-3-pro-preview"

# Cheap, fast model used to title conversations
TITLE_MODEL = os.getenv("TITLE_MODEL", "").strip() or "google/gemini-2.5-flash"

# OpenRouter API endpoint
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

# Data directory for conversation storage (point at a persistent disk in production)
DATA_DIR = os.getenv("DATA_DIR", "").strip() or "data/conversations"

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
