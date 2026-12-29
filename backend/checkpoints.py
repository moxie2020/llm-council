"""Progress of a running question, saved after every finished step.

If the server stops mid-run, the finished steps are still here. The owner can
then finish the run from any device; only the steps that are missing are
estimated, approved and paid for. Nothing resumes, and so spends, by itself.
"""

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from .config import CHECKPOINTS_DIR
from .durable import atomic_write_json

KEEP_DAYS = 30


def _path(run_id: str) -> Path:
    return Path(CHECKPOINTS_DIR) / f"{uuid.UUID(run_id)}.json"


def save(run_id: str, data: Dict[str, Any]) -> None:
    atomic_write_json(str(_path(run_id)), data)


def load(run_id: str) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(_path(run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def delete(run_id: str) -> None:
    _path(run_id).unlink(missing_ok=True)


def prune() -> None:
    for path in Path(CHECKPOINTS_DIR).glob("*.json"):
        if path.stat().st_mtime < time.time() - KEEP_DAYS * 86400:
            path.unlink(missing_ok=True)
