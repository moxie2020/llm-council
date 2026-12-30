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

# Calls that only serve the app: they get no project material and no reasoning setting
NO_CONTEXT_STAGES = ("title", "search")

# The share of the run's money a model's lookups draw on (see spending.RunTracker.open_pot)
current_pot: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar("current_pot", default=None)


def with_project_context(messages, stage: str, text: Optional[str] = None):
    """
    Messages with the project text at the start of the system message (or in a
    new one). First, because models use long material best when the instructions
    follow it, and because every step of a run then begins with the same text,
    which providers re-read at a lower price.
    """
    text = current_project_text.get() if text is None else text
    if not text or stage in NO_CONTEXT_STAGES:
        return messages
    block = f"{PROJECT_CONTEXT_HEADER}\n{text}"
    if messages and messages[0].get("role") == "system":
        first = dict(messages[0])
        first["content"] = f"{block}\n\n=== YOUR TASK ===\n{first['content']}"
        return [first, *messages[1:]]
    return [{"role": "system", "content": block}, *messages]
