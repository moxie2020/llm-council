"""Data safety: persistent-disk checks, automatic snapshots, backup and restore.

Everything the app keeps lives under one data root (the Render disk):

    conversations/   one JSON file per conversation            (DATA_DIR)
    settings.json    councils, perspectives, limits, UI prefs  (SETTINGS_PATH)
    spending.db      the cost ledger (SQLite)                  (SPENDING_DB_PATH)
    projects/        instructions, register, original documents (PROJECTS_DIR)
    knowledge.db     search index: derived, rebuilt if missing (KNOWLEDGE_DB_PATH)
    backups/         automatic snapshots                       (BACKUP_DIR)

Protections:
- ``startup_checks`` refuses to start when ``REQUIRE_PERSISTENT_DISK`` is set
  and the data root is not a mounted disk, so a Blueprint or plan change that
  drops the disk can't quietly run on an empty, ephemeral filesystem.
- Before a new app version first runs against the data, a snapshot is taken
  (original document files are hard-linked: they are read-only and never
  change, so a snapshot costs little space).
- ``build_archive`` produces a complete, verifiable zip for the owner to keep
  off-site; ``restore_archive`` and ``restore_snapshot`` put one back, after
  first moving the current data aside (nothing is deleted by a restore).
"""

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from . import config
from .durable import atomic_write_json, fsync_dir

DATA_FORMAT = 2  # bump when the layout of stored data changes
DATA_ROOT = Path(os.path.dirname(os.path.abspath(config.DATA_DIR)))
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", "").strip() or DATA_ROOT / "backups")
BACKUP_KEEP = int(os.getenv("BACKUP_KEEP", "5"))
def _code_fingerprint() -> str:
    """Identifies the deployed code when no commit ID is provided by the host."""
    h = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return "code-" + h.hexdigest()[:12]


# Render sets RENDER_GIT_COMMIT; the code fingerprint is the fallback, so an
# update is still noticed (and snapshotted) if that variable is ever missing.
APP_VERSION = (os.getenv("RENDER_GIT_COMMIT") or os.getenv("APP_VERSION") or _code_fingerprint()).strip()[:40]
MARKER = DATA_ROOT / ".council-data.json"
PENDING = DATA_ROOT / ".pending-restore.json"
PENDING_ARCHIVE = DATA_ROOT / ".pending-restore.zip"
SWAP = DATA_ROOT / ".restore-moves.json"  # exists only while a restore is moving data
MAX_RESTORE_BYTES = int(os.getenv("MAX_RESTORE_BYTES", str(5 * 1024 * 1024 * 1024)))

# Logical names inside a snapshot or archive -> configured locations
def _targets() -> Dict[str, Path]:
    return {
        "conversations": Path(config.DATA_DIR),
        "projects": Path(config.PROJECTS_DIR),
        "research": Path(config.RESEARCH_DIR),
        "packets": Path(config.PACKETS_DIR),
        "settings.json": Path(config.SETTINGS_PATH),
        "spending.db": Path(config.SPENDING_DB_PATH),
    }


class BackupError(Exception):
    pass


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _tree_size(path: Path, skip_readonly: bool = False) -> int:
    total = 0
    if path.is_file():
        return path.stat().st_size
    for p in path.rglob("*"):
        if p.is_file() and not (skip_readonly and _is_original(p)):
            total += p.stat().st_size
    return total


def _is_original(path: Path) -> bool:
    """A stored document version: read-only and never modified, so it can be hard-linked."""
    if not (path.name.startswith("v") and path.name[1:].isdigit()):
        return False
    return not (path.stat().st_mode & 0o222)  # mode bits, not os.access (which is always True for root)


def has_data() -> bool:
    t = _targets()
    if t["settings.json"].exists() or t["spending.db"].exists():
        return True
    conv, proj = t["conversations"], t["projects"]
    if conv.exists() and any(conv.glob("*.json")):
        return True
    return proj.exists() and any(p for p in proj.iterdir() if not p.name.startswith("."))


# --- Snapshots -----------------------------------------------------------------

def _copy_sqlite(src: Path, dst: Path) -> None:
    """Consistent copy of a live SQLite database (WAL included)."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a directory; original document files are hard-linked when possible."""
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".")]  # skips .incoming and temp dirs
        rel = Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in files:
            if name.startswith(".tmp-") or name.endswith(".part"):
                continue
            s, d = Path(root) / name, dst / rel / name
            if _is_original(s):
                try:
                    os.link(s, d)
                    continue
                except OSError:
                    pass
            shutil.copy2(s, d)


def create_snapshot(reason: str) -> Optional[Dict[str, Any]]:
    """
    Snapshot all stored data into BACKUP_DIR. Returns its description, or
    None if there is nothing to snapshot. Raises BackupError if the disk
    lacks space for it (the existing data is untouched either way).
    """
    t = _targets()
    if not any(p.exists() for p in t.values()):
        return None
    needed = sum(_tree_size(p, skip_readonly=True) for p in t.values() if p.exists())
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(BACKUP_DIR).free
    if free - needed < config.MIN_FREE_DISK_BYTES:
        raise BackupError(
            f"Not enough free disk space for a snapshot ({needed // (1024 * 1024):,} MB needed, "
            f"{free // (1024 * 1024):,} MB free)."
        )
    safe_reason = "".join(c if c.isalnum() or c in "-_" else "-" for c in reason)[:60]
    name = f"{_stamp()}-{safe_reason}"
    work = BACKUP_DIR / f".{name}.partial"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    for key, src in t.items():
        if not src.exists():
            continue
        if key == "spending.db":
            _copy_sqlite(src, work / key)
        elif src.is_dir():
            _copy_tree(src, work / key)
        else:
            shutil.copy2(src, work / key)
    info = {"name": name, "reason": reason, "created_at": _now(), "app_version": APP_VERSION,
            "data_format": DATA_FORMAT}
    atomic_write_json(str(work / "snapshot.json"), info)
    os.replace(work, BACKUP_DIR / name)
    fsync_dir(str(BACKUP_DIR))
    _prune_snapshots()
    return info


def list_snapshots() -> List[Dict[str, Any]]:
    if not BACKUP_DIR.exists():
        return []
    out = []
    for d in sorted(BACKUP_DIR.iterdir(), reverse=True):
        meta = d / "snapshot.json"
        if d.is_dir() and not d.name.startswith(".") and meta.exists():
            try:
                out.append(json.loads(meta.read_text()))
            except (OSError, ValueError):
                out.append({"name": d.name, "reason": "unreadable snapshot description"})
    return out


def _prune_snapshots() -> None:
    """Keep the newest BACKUP_KEEP automatic snapshots; pre-restore snapshots are never pruned."""
    auto = [s for s in list_snapshots() if not s.get("reason", "").startswith("before-restore")]
    for s in auto[BACKUP_KEEP:]:
        shutil.rmtree(BACKUP_DIR / s["name"], ignore_errors=True)


# --- Startup ---------------------------------------------------------------------

def startup_checks() -> Dict[str, Any]:
    """
    Run before the app serves requests. Refuses to start (RuntimeError) if a
    persistent disk is required but missing; snapshots the data before a new
    app version first runs against it.
    """
    status: Dict[str, Any] = {"data_root": str(DATA_ROOT), "app_version": APP_VERSION, "snapshot": None}
    if _truthy(os.getenv("REQUIRE_PERSISTENT_DISK")) and not os.path.ismount(DATA_ROOT):
        raise RuntimeError(
            f"REQUIRE_PERSISTENT_DISK is set but {DATA_ROOT} is not a mounted disk. Refusing to start, so "
            "nothing is written to temporary storage that a redeploy would erase. Attach the disk "
            "(render.yaml `disk:` block) or unset REQUIRE_PERSISTENT_DISK."
        )
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    status["restored"] = apply_pending_restore()
    for left in DATA_ROOT.glob(".restore-2*"):  # the working copy of a restore that was cut off
        shutil.rmtree(left, ignore_errors=True)
    marker = {}
    if MARKER.exists():
        try:
            marker = json.loads(MARKER.read_text())
        except (OSError, ValueError):
            marker = {}
    if marker.get("data_format", DATA_FORMAT) > DATA_FORMAT:
        print(f"WARNING: data was written by a newer app version (format {marker['data_format']}); "
              f"this version understands format {DATA_FORMAT}.")
    if marker.get("app_version") != APP_VERSION and has_data():
        try:
            status["snapshot"] = create_snapshot(f"before-{APP_VERSION[:12]}")
        except (BackupError, OSError, sqlite3.Error) as e:
            status["snapshot_error"] = str(e)
            print(f"WARNING: could not snapshot data before this version: {e}")
    history = (marker.get("history") or [])[-19:] + [{"app_version": APP_VERSION, "started_at": _now()}]
    atomic_write_json(str(MARKER), {
        "created_at": marker.get("created_at") or _now(),
        "data_format": max(DATA_FORMAT, marker.get("data_format", DATA_FORMAT)),
        "app_version": APP_VERSION,
        "history": history,
    })
    return status


# --- Archives (download / restore) -------------------------------------------------

def _add(z: zipfile.ZipFile, source: Path, name: str) -> str:
    """Put a file into the archive. The hash is of the very bytes that went in: the file may be replaced while the backup is made."""
    digest = hashlib.sha256()
    with open(source, "rb") as src:
        entry = zipfile.ZipInfo.from_file(source, name, strict_timestamps=False)
        entry.compress_type = zipfile.ZIP_DEFLATED
        with z.open(entry, "w", force_zip64=True) as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
                dst.write(chunk)
    return digest.hexdigest()


def build_archive(dest_dir: Optional[Path] = None) -> Path:
    """
    Write a complete zip of all stored data (except the derived search index)
    with a manifest of SHA-256 hashes, and return its path. The caller deletes it.
    """
    t = _targets()
    dest_dir = Path(dest_dir or DATA_ROOT / ".tmp")
    dest_dir.mkdir(parents=True, exist_ok=True)
    needed = sum(_tree_size(p) for p in t.values() if p.exists())
    if shutil.disk_usage(dest_dir).free - needed < config.MIN_FREE_DISK_BYTES:
        raise BackupError("Not enough free disk space to build the backup file.")
    fd, zip_path = tempfile.mkstemp(dir=dest_dir, prefix="backup-", suffix=".zip")
    os.close(fd)
    manifest: Dict[str, Any] = {"created_at": _now(), "app_version": APP_VERSION, "data_format": DATA_FORMAT,
                                "files": {}}
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for key, src in t.items():
                if not src.exists():
                    continue
                if key == "spending.db":
                    tmp_db = Path(zip_path + ".spending.db")
                    try:
                        _copy_sqlite(src, tmp_db)
                        manifest["files"][key] = _add(z, tmp_db, key)
                    finally:
                        tmp_db.unlink(missing_ok=True)
                elif src.is_dir():
                    for p in sorted(src.rglob("*")):
                        rel = p.relative_to(src)
                        if not p.is_file() or any(part.startswith(".") for part in rel.parts):
                            continue
                        arc = f"{key}/{rel.as_posix()}"
                        try:
                            manifest["files"][arc] = _add(z, p, arc)
                        except FileNotFoundError:  # deleted since the folder was listed
                            continue
                else:
                    manifest["files"][key] = _add(z, src, key)
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
        return Path(zip_path)
    except BaseException:
        Path(zip_path).unlink(missing_ok=True)
        raise


def _safe_member(name: str) -> Optional[PurePosixPath]:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or "\\" in name:
        return None
    if p.parts[0] not in ("conversations", "projects", "research", "packets", "settings.json", "spending.db", "manifest.json"):
        return None
    return p


def verify_archive(zip_path: Path) -> Dict[str, Any]:
    """Check an archive's structure and every file's hash before anything is changed."""
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise BackupError("That file is not a backup archive (not a zip file).")
    with z:
        try:
            manifest = json.loads(z.read("manifest.json"))
        except (KeyError, ValueError):
            raise BackupError("The archive has no valid manifest.json; it was not made by this app.")
        names = {i.filename for i in z.infolist() if not i.is_dir()}
        total = 0
        for info in z.infolist():
            if info.is_dir():
                continue
            if _safe_member(info.filename) is None:
                raise BackupError(f"The archive contains an unexpected path: {info.filename}")
            total += info.file_size
        if total > MAX_RESTORE_BYTES:
            raise BackupError("The archive is larger than the restore limit (MAX_RESTORE_BYTES).")
        files = manifest.get("files") or {}
        if set(files) != names - {"manifest.json"}:
            raise BackupError("The archive's contents don't match its manifest.")
        for name, digest in files.items():
            h = hashlib.sha256()
            with z.open(name) as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            if h.hexdigest() != digest:
                raise BackupError(f"{name} is damaged (hash mismatch). Nothing was restored.")
        if int(manifest.get("data_format", 0)) > DATA_FORMAT:
            raise BackupError("The archive was made by a newer version of the app; deploy that version first.")
        return {"files": len(files), "bytes": total, "created_at": manifest.get("created_at"),
                "app_version": manifest.get("app_version")}


class MixedData(RuntimeError):
    """A restore stopped halfway and could not be undone. The app must not run on a mixture of old and new data."""


def _undo_moves() -> bool:
    """Put everything back that an unfinished restore moved. True if there was one."""
    if not SWAP.exists():
        return False
    try:
        moves = json.loads(SWAP.read_text())
        for src, dst in reversed(moves):
            # A move that was made left nothing at its source
            if os.path.exists(dst) and not os.path.exists(src):
                os.replace(dst, src)
        for folder in {Path(dst).parent for _, dst in moves if Path(dst).parent.parent == BACKUP_DIR}:
            for note in [folder / "snapshot.json", *folder.glob(".tmp-*")]:
                note.unlink(missing_ok=True)
            try:
                folder.rmdir()
            except OSError:  # something else is in it; without its description it isn't offered as a snapshot
                pass
        SWAP.unlink()
    except (OSError, ValueError) as e:
        raise MixedData(f"A restore was interrupted and could not be undone ({e}). Old and new data are both on the disk, "
                        f"as listed in {SWAP}; nothing was deleted. The app doesn't start until this is resolved.") from e
    fsync_dir(str(DATA_ROOT))
    return True


def _swap_in(source_root: Path, label: str) -> Dict[str, Any]:
    """
    Move the current data aside into backups/before-restore-* and move the
    restored data into place: all of it or, after an error or a crash, none of
    it. Nothing is deleted.
    """
    t = _targets()
    aside = BACKUP_DIR / f"{_stamp()}-before-restore-{label}"
    aside.mkdir(parents=True, exist_ok=True)
    # The search index is derived: drop it so it is rebuilt from the restored files
    for suffix in ("", "-wal", "-shm"):
        Path(config.KNOWLEDGE_DB_PATH + suffix).unlink(missing_ok=True)
    old = [(dst, aside / key) for key, dst in t.items()]
    # SQLite side files belong to the database being moved
    old += [(Path(str(t["spending.db"]) + suffix), aside / f"spending.db{suffix}") for suffix in ("-wal", "-shm")]
    if (pending_restore() or {}).get("started"):  # done with once the restore is final
        old.append((PENDING, aside / "restore-request.json"))
    moves = [(src, dst) for src, dst in old if src.exists()]
    moves += [(source_root / key, dst) for key, dst in t.items() if (source_root / key).exists()]
    atomic_write_json(str(SWAP), [[str(src), str(dst)] for src, dst in moves])
    try:
        for src, dst in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
        atomic_write_json(str(aside / "snapshot.json"), {
            "name": aside.name, "reason": f"before-restore ({label})", "created_at": _now(),
            "app_version": APP_VERSION, "data_format": DATA_FORMAT,
        })
        fsync_dir(str(DATA_ROOT))
        SWAP.unlink()  # from here on the restore is final
    except OSError:
        _undo_moves()
        raise
    t["conversations"].mkdir(parents=True, exist_ok=True)  # not earlier: it would stand in the way of the old one
    fsync_dir(str(DATA_ROOT))
    return {"previous_data": aside.name}


def _drop_copy(staging: Path) -> None:
    if not SWAP.exists():  # while a restore isn't settled, what is missing here says which moves were made
        shutil.rmtree(staging, ignore_errors=True)


def restore_archive(zip_path: Path) -> Dict[str, Any]:
    """Verify an archive, then replace the current data with it (current data is kept aside)."""
    info = verify_archive(zip_path)
    staging = DATA_ROOT / f".restore-{_stamp()}"
    staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            for member in z.infolist():
                if member.is_dir() or member.filename == "manifest.json":
                    continue
                target = staging / Path(*_safe_member(member.filename).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                if target.parent.name and target.name.startswith("v") and target.name[1:].isdigit():
                    os.chmod(target, 0o444)
        result = _swap_in(staging, "archive")
    finally:
        _drop_copy(staging)
    return {**info, **result}


def restore_snapshot(name: str) -> Dict[str, Any]:
    src = BACKUP_DIR / name
    if "/" in name or name.startswith(".") or not (src / "snapshot.json").exists():
        raise BackupError(f"No snapshot named {name}.")
    staging = DATA_ROOT / f".restore-{_stamp()}"
    _copy_tree(src, staging)
    try:
        return _swap_in(staging, name[:20])
    finally:
        _drop_copy(staging)


# --- Restore requested from the app (applied at the next start) ---------------------

def stage_restore(kind: str, name: Optional[str] = None, upload: Optional[Path] = None) -> Dict[str, Any]:
    """
    Queue a restore to run at the next start, before anything opens the data
    (a live swap could race open databases and running deliberations).
    An uploaded archive is fully verified now, so a damaged file is refused
    up front.
    """
    if kind == "snapshot":
        if not name or "/" in name or name.startswith(".") or not (BACKUP_DIR / name / "snapshot.json").exists():
            raise BackupError(f"No snapshot named {name}.")
        request = {"type": "snapshot", "name": name}
    elif kind == "archive" and upload is not None:
        info = verify_archive(upload)
        os.replace(upload, PENDING_ARCHIVE)
        request = {"type": "archive", **info}
    else:
        raise BackupError("Unknown restore request.")
    request["requested_at"] = _now()
    atomic_write_json(str(PENDING), request)
    return request


def pending_restore() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(PENDING.read_text()) if PENDING.exists() else None
    except (OSError, ValueError):
        return None


def cancel_restore() -> bool:
    found = PENDING.exists()
    PENDING.unlink(missing_ok=True)
    PENDING_ARCHIVE.unlink(missing_ok=True)
    return found


def apply_pending_restore() -> Optional[Dict[str, Any]]:
    undone = _undo_moves()
    request = pending_restore()
    if undone or (request or {}).get("started"):
        cancel_restore()
        print("WARNING: the last restore was interrupted. The data from before it is in place.")
        return {**(request or {}), "error": "it was interrupted, and the data from before it is in place."}
    if request is None:
        cancel_restore()  # a request that can't be read, or an archive without one
        return None
    # Marked first: a restore that fails must not loop on every start
    atomic_write_json(str(PENDING), {**request, "started": _now()})
    try:
        if request["type"] == "snapshot":
            result = restore_snapshot(request["name"])
        else:
            result = restore_archive(PENDING_ARCHIVE)
        print(f"Restored data from {request['type']}; previous data kept in backups/{result['previous_data']}")
        return {**request, **result}
    except (BackupError, OSError, KeyError, zipfile.BadZipFile, sqlite3.Error) as e:
        print(f"WARNING: restore failed, current data left in place: {e}")
        return {**request, "error": str(e)}
    finally:
        cancel_restore()


def _cli(argv: List[str]) -> int:
    usage = ("usage: python -m backend.backup [list | snapshot | archive | "
             "restore-snapshot NAME | restore-archive PATH]")
    if not argv:
        print(usage)
        return 2
    cmd = argv[0]
    if cmd == "list":
        for s in list_snapshots():
            print(f"{s['name']}\t{s.get('reason', '')}\t{s.get('app_version', '')}")
    elif cmd == "snapshot":
        print(json.dumps(create_snapshot("manual"), indent=2))
    elif cmd == "archive":
        print(build_archive(DATA_ROOT / ".tmp"))
    elif cmd == "restore-snapshot" and len(argv) == 2:
        print(json.dumps(restore_snapshot(argv[1]), indent=2))
        print("Restored. Restart the service so the app reloads its data.")
    elif cmd == "restore-archive" and len(argv) == 2:
        print(json.dumps(restore_archive(Path(argv[1])), indent=2))
        print("Restored. Restart the service so the app reloads its data.")
    else:
        print(usage)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
