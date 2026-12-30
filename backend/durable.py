"""Crash-safe file writes for everything stored on the persistent disk.

A write goes to a uniquely named temporary file in the same directory, is
flushed to disk (fsync), then atomically renamed over the target, and the
directory entry is flushed too. A crash or power loss leaves either the old
file or the new one, never a truncated mix, and two writers never share a
temporary file.
"""

import json
import os
import tempfile
from typing import Any, Callable, Dict, Tuple


def fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # not supported on every filesystem
    finally:
        os.close(fd)


def atomic_write_bytes(path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    fsync_dir(directory)


def atomic_write_json(path: str, data: Any) -> None:
    atomic_write_bytes(path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))


class JsonCache:
    """
    JSON files that are listed often: each is parsed again only when it has
    changed (every write above makes a new file). `pick` reduces what is kept.
    Results are shared, so callers must not modify them.
    """

    def __init__(self, pick: Callable[[Any], Any] = lambda data: data):
        self._pick = pick
        self._known: Dict[str, Tuple[tuple, Any]] = {}

    def get(self, path: str) -> Any:
        stat = os.stat(path)  # before reading: a file replaced in between is read again next time
        version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        known = self._known.get(path)
        if known is None or known[0] != version:
            with open(path, encoding="utf-8") as f:
                known = self._known[path] = (version, self._pick(json.load(f)))
        return known[1]
