"""The council run currently executing (set per asyncio task).

Lives in its own module so the OpenRouter client can reach the run's spending
tracker without importing the spending module (which imports the council).
"""

import contextvars
from typing import Any, Optional

current_run: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar("current_run", default=None)
