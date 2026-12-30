"""What must not leave the app or be trusted: credentials, and addresses and labels that only a model wrote.

Texts come from strangers and can be megabytes long, so every pattern here
runs in linear time: no open-ended repetition before the part that decides.
"""

import re
from pathlib import PurePosixPath
from typing import Any, Optional, Set

_SECRET_FILE = re.compile(
    r"^(\.env(\..+)?|.+\.env|\.envrc|env\.(prod|production|local|staging|live)"
    r"|.*\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk|tfstate|tfvars|mobileprovision)(\..*)?|id_(rsa|dsa|ecdsa|ed25519).*"
    r"|\.(npmrc|pypirc|netrc|pgpass|git-credentials|htpasswd|dockercfg|vault-token)|kubeconfig(\..+)?|credentials"
    r"|(.*[-_. ])?(credential|secret|password|service[-_]?account)s?([-_. ].*)?\.(json|ya?ml|toml|ini|txt|csv|xml|properties)"
    r"|google-services\.json|googleservice-info\.plist)$", re.I)
_EXAMPLE = re.compile(r"\.(example|sample|template|dist)$", re.I)
_SECRET_DIR = {".aws", ".ssh", ".gnupg", ".kube", ".docker"}

_VALUES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,}|sk-[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"
               r"|AIza[\w\-]{35}|ya29\.[\w\-]{20,}|GOCSPX-[\w\-]{20,}|xox[abprs]-[\w\-]{10,}|(?:sk|rk|pk)_live_[A-Za-z0-9]{16,}|glpat-[\w\-]{20,}"
               r"|whsec_[\w+/=\-]{16,}|SG\.[\w\-]{16,64}\.[\w\-]{16,}|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|(?:dop|shpat|rnd|sbp)_[A-Za-z0-9_]{20,}"
               r"|council_[\w\-]{40,}|co[ar]_[\w\-]{40,})"),
    re.compile(r"(?<![\w\-.])eyJ[\w\-]{10,}\.eyJ[\w\-]{10,}\.[\w\-]{10,}"),
    re.compile(r"(?<=://)[^\s:/@]+:(?!\d{2,5}/)[^\s@]{1,200}(?=@)"),
]
_BEARER = re.compile(r"(?i)\b(bearer|basic)(\s+)([\w.+/=~\-]{16,})")
# "DB_PASSWORD=...", "password: ...", define('DB_PASSWORD', '...')
_ASSIGNED = re.compile(
    r"""(?i)(password|passwd|passphrase|secret|api[_-]?key|access[_-]?key|private[_-]?key|encryption[_-]?key|token)([\w\-]{0,30}["']?\s{0,20}(?:=>|:=|[:=]|(?<=["']),)\s{0,20})"""
    r"""(?:(["'])([^"'\s$<{]{8,400})\3|([^\s"'`<>${}()\[\],;]{6,400})(?=[\s"'`<>,;)\]}]|\Z))""")
_NAME = re.compile(r"[A-Za-z_]\w*(?:(?:\.|::|->)[A-Za-z_]\w*)+")  # settings.api_key: where a value comes from, not a value
_PLAIN_WORDS = {"string", "number", "boolean", "optional", "required", "undefined", "integer", "default", "changeme", "password", "secret", "false", "null", "none"}
WITHHELD = "[possible credential withheld]"


def _secret_value(name: str, how: str, quoted: Optional[str], plain: Optional[str]) -> bool:
    """Whether what is assigned to a name like "password" looks like the secret itself rather than code or prose about it."""
    value = quoted or plain or ""
    mixed = bool(re.search(r"\d", value) and re.search(r"[A-Za-z]", value))
    if name.lower() == "token" and not (mixed and len(value) >= 16):  # "tokens: 128000", "token = next_token"
        return False
    if quoted:
        return True
    if value.lower() in _PLAIN_WORDS or _NAME.fullmatch(value):
        return False
    # An environment variable or a YAML setting in capitals holds the value itself; elsewhere it has to look random
    setting = name.isupper() and how.rstrip().endswith(("=", ":")) and " =" not in how
    return setting or (mixed and len(value) >= 8)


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
    text = _BEARER.sub(lambda m: f"{m[1]}{m[2]}{WITHHELD}" if re.search(r"\d", m[3]) else m[0], text)
    return _ASSIGNED.sub(lambda m: f"{m[1]}{m[2]}{m[3] or ''}{WITHHELD}{m[3] or ''}" if _secret_value(m[1], m[2], m[4], m[5]) else m[0], text)


# --- Addresses --------------------------------------------------------------------------

URL = re.compile(r"https?://[^\s<>\"'\]|]+")


def clean_url(url: str) -> str:
    """An address without the punctuation of the sentence around it."""
    url = url.rstrip(".,;:*")
    while url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1]
    return url


def links(*texts: Optional[str]) -> Set[str]:
    """
    Addresses in texts that a person or a source wrote. Never use it on what a
    model wrote: a misled model could put private text into an address, and
    opening it would send that text out.
    """
    return {clean_url(u) for t in texts for u in URL.findall(t or "")}


def whole(value: Any) -> Any:
    """
    A text, or lists and records of texts, without halves of characters. One
    can arrive in two pieces of a stream, or alone where a text was cut; it
    can't be stored or sent on.
    """
    if isinstance(value, list):
        return [whole(v) for v in value]
    if isinstance(value, dict):
        return {k: whole(v) for k, v in value.items()}
    if not isinstance(value, str):
        return value
    try:
        value.encode("utf-8")
        return value
    except UnicodeEncodeError:
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
