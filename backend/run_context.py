"""The council run currently executing (set per asyncio task).

Lives in its own module so the OpenRouter client can reach the run's spending
tracker without importing the spending module (which imports the council).
"""

import contextvars
from typing import Any, Optional

current_run: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar("current_run", default=None)

# Project instructions, retrieved material, earlier turns and research for the run, added to every paid
# call except title generation. Set before the run's tracker is used so the
# per-call cost bound (computed from the real messages) includes it.
current_project_text: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "current_project_text", default=None
)

PROJECT_CONTEXT_HEADER = "=== PROJECT CONTEXT AND BACKGROUND (supplied by the application) ==="


def with_project_context(messages, stage: str, text: Optional[str] = None):
    """Messages with the project text merged into the system message (or a new one first)."""
    text = current_project_text.get() if text is None else text
    if not text or stage == "title":
        return messages
    block = f"{PROJECT_CONTEXT_HEADER}\n{text}"
    if messages and messages[0].get("role") == "system":
        first = dict(messages[0])
        first["content"] = f"{first['content']}\n\n{block}"
        return [first, *messages[1:]]
    return [{"role": "system", "content": block}, *messages]
