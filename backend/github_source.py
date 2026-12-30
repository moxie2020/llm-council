"""Read-only access to the GitHub repositories the owner authorised for a project.

A repository is read as a snapshot of one exact commit, downloaded once
through GitHub's API and searched locally, so every model in a run sees the
same files. Commits, comparisons and pull requests are read live. This module
only ever sends GET requests, except to create its own short-lived,
read-only installation token.
"""

import asyncio
import base64
import json
import os
import re
import sqlite3
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote

import httpx

from . import config, projects, safety

API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-]{0,38}/[A-Za-z0-9._\-]{1,100}$")
REF_RE = re.compile(r"^(?![\-/.])(?!.*(?:\.\.|//|@\{))[A-Za-z0-9._/\-+#]{1,200}$")
MAX_FILE_BYTES = 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MAX_FILES = 60_000
KEEP_SNAPSHOTS = 3
MAX_LIST_PAGES = 10
_locks: Dict[str, asyncio.Lock] = {}
_app_tokens: Dict[str, tuple] = {}


class SourceError(Exception):
    """A source could not be read. The message is safe to show and to give to a model."""


def configured() -> Optional[str]:
    if config.GITHUB_APP_ID and config.GITHUB_APP_PRIVATE_KEY:
        return "app"
    return "token" if config.GITHUB_TOKEN else None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def signed_jwt(claims: Dict[str, Any], private_key: str) -> str:
    """An RS256 JSON web token (GitHub Apps and Google service accounts both sign in with one)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    try:
        key = serialization.load_pem_private_key(private_key.encode(), password=None)
    except (ValueError, TypeError):
        raise SourceError("The private key set on the server is not a valid key.")
    body = f"{_b64(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())}.{_b64(json.dumps(claims).encode())}"
    return f"{body}.{_b64(key.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))}"


async def _send(method: str, path: str, token: str, **kwargs) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "llm-council"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.request(method, f"{API}{path}", headers=headers, **kwargs)
    except httpx.HTTPError as e:
        raise SourceError(f"GitHub could not be reached ({type(e).__name__}).")
    if r.status_code in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
        raise SourceError("GitHub's hourly request limit was reached. Try again later.")
    if r.status_code == 401:
        raise SourceError("GitHub refused the sign-in set on the server. It may have expired.")
    if r.status_code in (403, 404):
        raise SourceError("GitHub has no such item, or the connection has no access to it.")
    if r.status_code >= 300:
        raise SourceError(f"GitHub answered with HTTP {r.status_code}.")
    return r


async def _token(repo: Optional[str] = None) -> str:
    kind = configured()
    if kind is None:
        raise SourceError("GitHub is not connected. The connection is set up on the server (see docs/CONNECTIONS.md).")
    if kind == "token":
        return config.GITHUB_TOKEN
    key = repo or ""
    if key in _app_tokens and _app_tokens[key][1] > time.time() + 120:
        return _app_tokens[key][0]
    now = int(time.time())
    app = signed_jwt({"iat": now - 60, "exp": now + 540, "iss": config.GITHUB_APP_ID}, config.GITHUB_APP_PRIVATE_KEY)
    if repo:
        installation = (await _send("GET", f"/repos/{repo}/installation", app)).json()["id"]
        # Limited to this one repository and to reading, whatever the App itself may do
        body = {"repositories": [repo.split("/")[1]],
                "permissions": {"contents": "read", "metadata": "read", "pull_requests": "read"}}
        token = (await _send("POST", f"/app/installations/{installation}/access_tokens", app, json=body)).json()["token"]
        _app_tokens[key] = (token, time.time() + 3300)
        return token
    return app


async def _get(repo: str, path: str = "", **params: Any) -> Any:
    if not REPO_RE.match(repo) or repo.endswith((".", "..")):
        raise SourceError("Not a valid repository name.")
    return (await _send("GET", f"/repos/{repo}{path}", await _token(repo), params=params)).json()


async def list_repositories() -> List[Dict[str, Any]]:
    """Repositories the server's connection can read. Nothing is used until the owner adds it to a project."""
    keep = lambda r: {"repo": r["full_name"], "private": r["private"], "default_branch": r["default_branch"],  # noqa: E731
                      "description": (r.get("description") or "")[:200], "pushed_at": r.get("pushed_at")}

    async def pages(path: str, token: str, key: Optional[str] = None, **params: Any) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        for page in range(1, MAX_LIST_PAGES + 1):
            data = (await _send("GET", path, token, params={"per_page": 100, "page": page, **params})).json()
            rows = data[key] if key else data
            found += rows
            if len(rows) < 100:
                break
        return found

    if configured() != "app":
        return [keep(r) for r in await pages("/user/repos", await _token(), sort="pushed")]
    out = []
    app = await _token()
    for inst in await pages("/app/installations", app):
        token = (await _send("POST", f"/app/installations/{inst['id']}/access_tokens", app,
                             json={"permissions": {"metadata": "read"}})).json()["token"]
        out += [keep(r) for r in await pages("/installation/repositories", token, "repositories")]
    return out


async def describe(repo: str, branch: Optional[str] = None) -> Dict[str, Any]:
    """{repo, branch, private}: checks access before the owner's choice is saved."""
    info = await _get(repo)
    branch = branch or info["default_branch"]
    await resolve(repo, branch)
    return {"repo": info["full_name"], "branch": branch, "private": info["private"]}


async def resolve(repo: str, ref: str) -> Dict[str, Any]:
    """The exact commit a branch, tag or commit ID names now."""
    if not REF_RE.match(ref):
        raise SourceError("Not a valid branch or commit.")
    c = await _get(repo, f"/commits/{ref.replace('#', '%23')}")
    return {"commit": c["sha"], "committed_at": c["commit"]["committer"]["date"],
            "message": c["commit"]["message"].split("\n")[0][:200]}


# --- Snapshots ---------------------------------------------------------------------------

def _db_path(repo: str, commit: str) -> Path:
    return Path(config.REPO_CACHE_DIR) / f"{repo.replace('/', '__').lower()}__{commit}.db"


def _unpack(archive: str, target: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    os.close(fd)
    try:
        with closing(sqlite3.connect(tmp)) as db, tarfile.open(archive, "r:gz") as tar:
            db.execute("CREATE TABLE files (path TEXT PRIMARY KEY, size INTEGER, text TEXT, note TEXT)")
            total = 0
            for i, member in enumerate(tar):
                path = member.name.split("/", 1)[1] if "/" in member.name else ""
                if not path or not (member.isfile() or member.issym()):
                    continue
                total += member.size
                if i > MAX_FILES or total > MAX_UNPACKED_BYTES:
                    raise SourceError("The repository is too large to take a snapshot of.")
                text = note = None
                if member.issym():
                    note = "symbolic link, not followed"
                elif safety.is_secret_path(path):
                    note = "withheld: this kind of file usually holds credentials"
                elif member.size > MAX_FILE_BYTES:
                    note = "too large to read"
                else:
                    data = tar.extractfile(member).read()
                    try:
                        if b"\x00" in data[:8192]:
                            raise UnicodeDecodeError("utf-8", b"", 0, 1, "binary")
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        note = "not a text file"
                db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", (path, member.size, text, note))
            db.commit()
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


async def snapshot(repo: str, commit: str) -> Path:
    """The local snapshot of a commit, downloading it if needed."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SourceError("A snapshot needs a full commit ID.")
    target = _db_path(repo, commit)
    async with _locks.setdefault(str(target), asyncio.Lock()):
        if target.exists():
            os.utime(target)
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        projects.ensure_space(config.MAX_REPO_BYTES)
        token = await _token(repo)
        fd, archive = tempfile.mkstemp(dir=target.parent, suffix=".tar.gz")
        os.close(fd)
        try:
            size = 0
            url = f"{API}/repos/{repo}/tarball/{commit}"
            headers = {"Authorization": f"Bearer {token}", "User-Agent": "llm-council"}
            async with httpx.AsyncClient(timeout=120) as client:
                r = await client.get(url, headers=headers)
                if r.status_code in (301, 302, 307):  # a signed download address on GitHub's own host
                    url, headers = r.headers["location"], {"User-Agent": "llm-council"}
                    if httpx.URL(url).host != "codeload.github.com":
                        raise SourceError("GitHub sent the download to an unexpected address.")
                    async with client.stream("GET", url, headers=headers) as body:
                        if body.status_code != 200:
                            raise SourceError(f"The repository could not be downloaded (HTTP {body.status_code}).")
                        with open(archive, "wb") as out:
                            async for chunk in body.aiter_bytes():
                                size += len(chunk)
                                if size > config.MAX_REPO_BYTES:
                                    raise SourceError("The repository is too large to take a snapshot of.")
                                out.write(chunk)
                else:
                    raise SourceError(f"The repository could not be downloaded (HTTP {r.status_code}).")
            await asyncio.to_thread(_unpack, archive, target)
        except (httpx.HTTPError, tarfile.TarError, EOFError, OSError) as e:
            raise SourceError(f"The repository could not be downloaded ({type(e).__name__}).")
        finally:
            Path(archive).unlink(missing_ok=True)
        same = sorted(target.parent.glob(f"{repo.replace('/', '__').lower()}__*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in same[KEEP_SNAPSHOTS:]:
            old.unlink(missing_ok=True)
        return target


def forget(repo: str) -> None:
    """Remove the local copies of a repository no project uses any more."""
    if any(r["repo"].lower() == repo.lower() for p in projects.list_projects()
           for r in (projects.get_project(p["id"]) or {}).get("connections", {}).get("github", [])):
        return
    for path in Path(config.REPO_CACHE_DIR).glob(f"{repo.replace('/', '__').lower()}__*.db"):
        path.unlink(missing_ok=True)


def _each(db_path: Path, sql: str, params: tuple = ()) -> Iterator[tuple]:
    """Rows one at a time: file texts must not all be in memory at once."""
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as db:
        yield from db.execute(sql, params)


def _rows(db_path: Path, sql: str, params: tuple = ()) -> List[tuple]:
    return list(_each(db_path, sql, params))


def files(db_path: Path) -> List[Dict[str, Any]]:
    return [{"path": p, "size": s, "note": n} for p, s, n in _rows(db_path, "SELECT path, size, note FROM files ORDER BY path")]


def read(db_path: Path, path: str) -> str:
    rows = _rows(db_path, "SELECT text, note FROM files WHERE path = ?", (path.strip("/"),))
    if not rows:
        raise SourceError(f"There is no file “{path}” in this snapshot.")
    if rows[0][0] is None:
        raise SourceError(f"“{path}” can't be read: {rows[0][1]}.")
    return safety.redact(rows[0][0])


def search(db_path: Path, query: str, folder: str = "", limit: int = 40) -> Dict[str, Any]:
    """Lines containing the query, or failing that, files containing most of its words."""
    like = lambda s: "%" + re.sub(r"([%_\\])", r"\\\1", s) + "%"  # noqa: E731
    prefix = folder.strip("/") + "/" if folder.strip("/") else ""
    where = "text IS NOT NULL AND substr(path, 1, ?) = ?"
    base = (len(prefix), prefix)
    hits, more = [], False
    for path, text in _each(db_path, f"SELECT path, text FROM files WHERE {where} AND text LIKE ? ESCAPE '\\' ORDER BY path",
                            (*base, like(query))):
        for number, line in enumerate(text.split("\n"), 1):
            if query.lower() in line.lower():
                if len(hits) >= limit:
                    more = True
                    break
                hits.append({"path": path, "line": number, "text": safety.redact(line.strip()[:240])})
        if more:
            break
    if hits:
        return {"kind": "lines", "hits": hits, "more": more}
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w{3,}", query)))[:8]
    if not words:
        return {"kind": "lines", "hits": [], "more": False}
    score = " + ".join("((text LIKE ? ESCAPE '\\') + 2 * (path LIKE ? ESCAPE '\\'))" for _ in words)
    params = [like(w) for w in words for _ in range(2)]
    rows = _rows(db_path, f"SELECT path, size, {score} AS score FROM files WHERE {where} AND score > 0 ORDER BY score DESC, path LIMIT ?",
                 (*params, *base, limit))
    return {"kind": "files", "hits": [{"path": p, "size": s, "score": n} for p, s, n in rows], "more": len(rows) == limit}


# --- History (live) -------------------------------------------------------------------------

def _commit(c: Dict[str, Any]) -> Dict[str, Any]:
    return {"commit": c["sha"], "date": c["commit"]["committer"]["date"], "message": safety.redact(c["commit"]["message"][:1500])}


def _change(f: Dict[str, Any], limit: int = 6000) -> Dict[str, Any]:
    hidden = safety.is_secret_path(f["filename"])
    patch = None if hidden else safety.redact(f.get("patch") or "")
    return {"path": f["filename"], "status": f["status"], "additions": f["additions"], "deletions": f["deletions"],
            "patch": patch[:limit] if patch else None, "patch_cut": bool(patch and len(patch) > limit),
            "note": "withheld: this kind of file usually holds credentials" if hidden else None}


async def commits(repo: str, ref: str, path: str = "", limit: int = 30) -> List[Dict[str, Any]]:
    params = {"sha": ref, "per_page": min(limit, 100), **({"path": path} if path else {})}
    return [_commit(c) for c in await _get(repo, "/commits", **params)]


async def compare(repo: str, base: str, head: str) -> Dict[str, Any]:
    if not REF_RE.match(base) or not REF_RE.match(head):
        raise SourceError("Not a valid branch or commit.")
    c = await _get(repo, f"/compare/{base.replace('#', '%23')}...{head.replace('#', '%23')}")
    return {"base": c["base_commit"]["sha"], "head": (c["commits"][-1] if c["commits"] else c["base_commit"])["sha"],
            "ahead_by": c["ahead_by"], "behind_by": c["behind_by"], "commits": [_commit(x) for x in c["commits"][-50:]],
            "files": [_change(f) for f in c.get("files") or []]}


async def branches(repo: str) -> Dict[str, Any]:
    """{"names", "more"}: the repository's branches."""
    names: List[str] = []
    for page in range(1, 4):
        found = await _get(repo, "/branches", per_page=100, page=page)
        names += [b["name"] for b in found]
        if len(found) < 100:
            return {"names": names, "more": False}
    return {"names": names, "more": True}


async def read_at(repo: str, path: str, ref: str) -> Dict[str, Any]:
    """{"commit", "text"}: one file as it is on another branch, tag or commit than the snapshot."""
    path = path.strip("/")
    if safety.is_secret_path(path):
        raise SourceError(f"“{path}” can't be read: withheld: this kind of file usually holds credentials.")
    if not path or ".." in path.split("/"):
        raise SourceError("Not a valid path.")
    commit = (await resolve(repo, ref))["commit"]
    found = await _get(repo, f"/contents/{quote(path)}", ref=commit)
    if not isinstance(found, dict) or found.get("type") != "file":
        raise SourceError(f"“{path}” is not a file at that version.")
    if found.get("encoding") != "base64" or found.get("size", 0) > MAX_FILE_BYTES:
        raise SourceError(f"“{path}” is too large to read at another version.")
    try:
        data = base64.b64decode(found["content"])
        if b"\x00" in data[:8192]:
            raise ValueError("binary")
        return {"commit": commit, "text": safety.redact(data.decode("utf-8"))}
    except ValueError:  # UnicodeDecodeError is one too
        raise SourceError(f"“{path}” is not a text file.")


async def pull_requests(repo: str, state: str = "all") -> List[Dict[str, Any]]:
    return [{"number": p["number"], "title": p["title"], "state": "merged" if p.get("merged_at") else p["state"],
             "head": p["head"]["ref"], "base": p["base"]["ref"], "updated_at": p["updated_at"]}
            for p in await _get(repo, "/pulls", state=state if state in ("open", "closed", "all") else "all", per_page=50)]


async def pull_request(repo: str, number: int) -> Dict[str, Any]:
    p = await _get(repo, f"/pulls/{int(number)}")
    changed = await _get(repo, f"/pulls/{int(number)}/files", per_page=100)
    return {"number": p["number"], "title": p["title"], "state": "merged" if p.get("merged_at") else p["state"],
            "description": safety.redact((p.get("body") or "")[:6000]), "base": p["base"]["sha"], "head": p["head"]["sha"],
            "changed_files": p["changed_files"], "files": [_change(f) for f in changed]}
