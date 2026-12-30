"""Keeps credentials out of prompts: files that hold secrets, and secret-looking values inside other files."""

import re
from pathlib import PurePosixPath

_SECRET_FILE = re.compile(
    r"^(\.env(\..+)?|.*\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk|tfstate|tfvars|mobileprovision)(\..*)?|id_(rsa|dsa|ecdsa|ed25519).*"
    r"|\.(npmrc|pypirc|netrc|pgpass|git-credentials|htpasswd)|.*(credential|secret|service[-_]?account)s?.*\.(json|ya?ml|toml|ini|txt|xml|properties)"
    r"|google-services\.json|googleservice-info\.plist)$", re.I)
_EXAMPLE = re.compile(r"\.(example|sample|template|dist)$", re.I)
_SECRET_DIR = {".aws", ".ssh", ".gnupg", ".kube"}

_VALUES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,}|sk-[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"
               r"|AIza[\w\-]{35}|ya29\.[\w\-]{20,}|xox[abprs]-[\w\-]{10,}|(?:sk|rk|pk)_live_[A-Za-z0-9]{16,}|glpat-[\w\-]{20,}"
               r"|council_[\w\-]{40,}|coa_[\w\-]{40,}|eyJ[\w\-]{10,}\.eyJ[\w\-]{10,}\.[\w\-]{10,})"),
    re.compile(r"(?<=://)[^\s:/@]+:[^\s:/@]+(?=@)"),
]
_ASSIGNED = re.compile(
    r"""(?i)(\b[\w.\-]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)["']?\s*[:=]\s*)(["'])([^"'\s$<{]{8,})\2""")
WITHHELD = "[possible credential withheld]"


def is_secret_path(path: str) -> bool:
    p = PurePosixPath(path)
    return bool(_SECRET_DIR & set(p.parts[:-1])) or bool(_SECRET_FILE.match(p.name) and not _EXAMPLE.search(p.name))


_LABELS = re.compile(r"\[(?=[ES]\d)([ES\d,;\s–-]{2,80})\]")


def old_labels(text: str) -> str:
    """Evidence and excerpt labels in an earlier answer, renamed so they can't be taken for the ones given out in this run."""
    return _LABELS.sub(lambda m: f"[earlier {m[1].lower()}]", text)


def redact(text: str) -> str:
    """Text with anything that looks like a credential withheld. Stored originals are never changed."""
    for pattern in _VALUES:
        text = pattern.sub(WITHHELD, text)
    return _ASSIGNED.sub(lambda m: f"{m[1]}{m[2]}{WITHHELD}{m[2]}", text)
