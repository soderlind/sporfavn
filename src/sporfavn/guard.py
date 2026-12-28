"""Reject content that looks like secrets before it is written to disk in plain text."""

from __future__ import annotations

import re

# Formats that are secrets wherever they appear.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("PyPI token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{34,}\b")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Stripe key", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{20,}")),
    ("Azure key", re.compile(r"(?:AccountKey|SharedAccessKey)=[A-Za-z0-9+/]{40,}={0,2}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
)

# Places where a secret is usually written. The value decides, since memories often
# describe how passwords are handled without containing one.
# The scheme has a maximum length, or text such as "a.a.a..." takes quadratic time.
_URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.-]{0,30}://([^\s:/@]*):([^\s/@]+)@", re.IGNORECASE)
_BEARER = re.compile(r"\bbearer\s+([\w.~+/=-]{16,})", re.IGNORECASE)
_ASSIGNED = re.compile(
    r"(?:password|passwd|passphrase|pwd|secret|token|(?:api|access|secret|private)[_-]?key)"
    r"[\"'`*]{0,3}\s*[:=]\**\s*"  # also "key": in JSON and **Password:** in Markdown
    r"(?:\"(?P<double>[^\"\s]{8,})\"|'(?P<single>[^'\s]{8,})'|`?(?P<bare>[^\s\"'`,;]{8,}))",
    re.IGNORECASE,
)

# What may stand in for a secret. Each must match the whole value: a real password can contain
# parentheses, slashes or percent signs too.
_TEMPLATE = re.compile(r"\$\w+|\$[{(].*|%\w+%|%\(\w+\)?s?|\{+[^{}]*\}*|<[^<>]*>?")  # $VAR ${VAR} %VAR% {var} <var>
_CONSTANT = re.compile(r"[A-Z]{2,}(?:_[A-Z0-9]+)+")  # GITHUB_TOKEN_2
_CODE = re.compile(r"[A-Za-z_]+(?:\.[A-Za-z_]\w*)+|[A-Za-z_]+(?:\.\w+)*[(\[].*")  # process.env.KEY, getenv(...
_LOCATION = re.compile(
    r"[a-z][a-z0-9+.-]*://.*"  # op://vault/item
    r"|(?:\.{1,2}|~)/[\w./-]+"
    r"|/[A-Z]?[a-z]+/[\w./-]+"
    r"|/?[a-z0-9_.-]+(?:/[a-z0-9_.-]+)+"  # only lowercase, unlike base64
    r"|(?:[\w.-]+/)+[\w-]+\.[a-z]{2,5}"
)
_EXAMPLE = re.compile(r"your|example|changeme|change-me|placeholder|redacted|dummy|xxx|\*{3}|\.{3}|…", re.IGNORECASE)
_CAPITALS = re.compile(r"[A-Z_]+")
_DEFAULT_PASSWORDS = {"password", "passwd", "pass", "pwd", "secret", "token", "postgres", "root", "admin", "test"}


def _looks_random(value: str) -> bool:
    """Letters with at least two digits, or a digit and a symbol. Not `1Password`, `hunter2` or plain words."""
    digits = len(re.findall(r"\d", value))
    symbol = re.search(r"[!@#$%^&*+=~]", value)
    return bool(re.search(r"[A-Za-z]", value)) and (digits >= 2 or (digits == 1 and symbol is not None))


def _url_password(text: str) -> bool:
    for user, password in _URL_PASSWORD.findall(text):
        default = password == user or password.lower() in _DEFAULT_PASSWORDS
        placeholders = _CAPITALS.fullmatch(user) and _CAPITALS.fullmatch(password)  # USER:PASSWORD
        if not (default or placeholders or _TEMPLATE.fullmatch(password) or _EXAMPLE.search(password)):
            return True
    return False


def _bearer_token(text: str) -> bool:
    return any(_looks_random(value) and not _EXAMPLE.search(value) for value in _BEARER.findall(text))


def _assigned_secret(text: str) -> bool:
    for match in _ASSIGNED.finditer(text):
        quoted = match["double"] or match["single"]
        # Markdown and punctuation can follow a bare value: (password=$TOKEN).
        value = quoted or match["bare"].rstrip("*.)]")
        # Code is only a reference outside quotes; inside them it is the text itself.
        stand_ins = (_TEMPLATE, _CONSTANT, _LOCATION) if quoted else (_TEMPLATE, _CONSTANT, _LOCATION, _CODE)
        if (
            _looks_random(quoted or match["bare"].rstrip("*"))
            and not _EXAMPLE.search(value)
            and not any(p.fullmatch(value) for p in stand_ins)
        ):
            return True
    return False


def find_secret(*texts: str | None) -> str | None:
    """Return the kind of secret found, or None. The value itself is never returned."""
    for text in texts:
        if not text:
            continue
        for kind, pattern in _PATTERNS:
            if pattern.search(text):
                return kind
        if _url_password(text):
            return "password in a URL"
        if _bearer_token(text):
            return "bearer token"
        if _assigned_secret(text):
            return "password or key"
    return None
