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
_URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.-]*://([^\s:/@]*):([^\s/@]+)@", re.IGNORECASE)
_BEARER = re.compile(r"\bbearer\s+([\w.~+/=-]{16,})", re.IGNORECASE)
_ASSIGNED = re.compile(
    r"(?:password|passwd|passphrase|pwd|secret|token|(?:api|access|secret|private)[_-]?key)"
    r"[\"']?\s*[:=]\s*[\"'`]?([^\s\"'`,;]{8,})",
    re.IGNORECASE,
)
# Variables, calls, paths, templates and example values point to a secret without being one.
_REFERENCE = re.compile(
    r"^[$%]|[()\[\]{}<>]|://|\*\*|\.\.\.|…"
    r"|^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$"
    r"|^[A-Z_]+$|^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$"
    r"|^[~.]{0,2}[\w.-]*(?:/[\w.-]+)+$"
)
_EXAMPLE = re.compile(r"your|example|changeme|change-me|placeholder|redacted|dummy|xxx", re.IGNORECASE)
_DEFAULT_PASSWORDS = {"password", "passwd", "pass", "pwd", "secret", "token", "postgres", "root", "admin", "test"}


def _is_stand_in(value: str) -> bool:
    return bool(_REFERENCE.search(value) or _EXAMPLE.search(value))


def _looks_random(value: str) -> bool:
    """Letters with at least two digits, or a digit and a symbol. Not `1Password`, `hunter2` or plain words."""
    digits = len(re.findall(r"\d", value))
    symbol = re.search(r"[!@#$%^&*+=~]", value)
    return bool(re.search(r"[A-Za-z]", value)) and (digits >= 2 or (digits == 1 and symbol is not None))


def find_secret(*texts: str | None) -> str | None:
    """Return the kind of secret found, or None. The value itself is never returned."""
    for text in texts:
        if not text:
            continue
        for kind, pattern in _PATTERNS:
            if pattern.search(text):
                return kind
        for user, password in _URL_PASSWORD.findall(text):
            if password != user and password.lower() not in _DEFAULT_PASSWORDS and not _is_stand_in(password):
                return "password in a URL"
        for kind, pattern in (("bearer token", _BEARER), ("password or key", _ASSIGNED)):
            if any(_looks_random(value) and not _is_stand_in(value) for value in pattern.findall(text)):
                return kind
    return None
