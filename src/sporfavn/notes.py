"""Note format: one readable Markdown file per memory, with simple front matter.

Example:

    ---
    id: 3f9c2a1b7d4e
    title: "Use uv, not pip"
    scope: repo
    repo: github.com/owner/repo
    source: "README.md"
    auto: true
    tags: python, tooling
    created: 2026-12-05T15:00:00+01:00
    updated: 2026-12-05T15:00:00+01:00
    confirmed: 2026-12-06T09:00:00+01:00
    ---

    The content itself.

Title and source are written as JSON strings so that colons, quotes and
line breaks survive a round trip. `auto: true` means Copilot saved the memory on
its own initiative, not because the user asked. `confirmed` is when the user last confirmed
that the memory is still correct. The `owner` scope has `repo: github.com/owner/*` and applies
to all of the owner's repositories. Unquoted values are also accepted when editing by hand.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime

from sporfavn.repo import normalize_owner, normalize_repo

SHARED = "shared"
REPO = "repo"
OWNER = "owner"
SCOPES = (SHARED, REPO, OWNER)
MAX_TAGS = 10

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_FIELD_ORDER = ("id", "title", "scope", "repo", "origin", "source", "auto", "tags", "created", "updated", "confirmed")
_QUOTED_FIELDS = {"title", "source"}


class NoteFormatError(ValueError):
    pass


@dataclass
class Note:
    id: str
    title: str
    content: str
    scope: str
    repo: str | None = None
    source: str | None = None
    created: str = ""
    updated: str = ""
    # The repository a shared memory was saved from, for traceability.
    origin: str | None = None
    auto: bool = False
    tags: list[str] = field(default_factory=list)
    confirmed: str = ""
    # Hash of the file the note was read from, to notice changes before writing. Never stored.
    version: str = ""


def new_id() -> str:
    return secrets.token_hex(6)


def text_version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def validate_id(note_id: str) -> str:
    note_id = note_id.strip().lower()
    if not ID_PATTERN.match(note_id):
        raise ValueError(f"Invalid note ID: {note_id!r}")
    return note_id


_TAG = re.compile(r"[^\w-]+")


def normalize_tags(tags: list[str] | str | None) -> list[str]:
    """Lowercase, only word characters and hyphens, no duplicates."""
    if not tags:
        return []
    if isinstance(tags, str):
        tags = tags.split(",")
    out: list[str] = []
    for tag in tags:
        clean = _TAG.sub("-", str(tag).strip().lower().lstrip("#")).strip("-")
        if clean and clean not in out:
            out.append(clean[:40])
    if len(out) > MAX_TAGS:
        raise ValueError(f"At most {MAX_TAGS} tags per memory")
    return out


def _format_value(key: str, value: str) -> str:
    if key in _QUOTED_FIELDS:
        return json.dumps(value, ensure_ascii=False)
    return value


def _parse_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    return raw


def render(note: Note) -> str:
    values = {
        "id": note.id,
        "title": note.title,
        "scope": note.scope,
        "repo": note.repo,
        "origin": note.origin,
        "source": note.source,
        "auto": "true" if note.auto else None,
        "tags": ", ".join(note.tags) or None,
        "created": note.created,
        "updated": note.updated,
        "confirmed": note.confirmed or None,
    }
    lines = ["---"]
    for key in _FIELD_ORDER:
        value = values[key]
        if value:
            lines.append(f"{key}: {_format_value(key, value)}")
    lines.append("---")
    body = note.content.strip("\n")
    return "\n".join(lines) + "\n\n" + body + "\n"


def parse(text: str, fallback_id: str | None = None) -> Note:
    version = text_version(text)
    text = text.lstrip("\ufeff")
    # Not splitlines(): it also breaks on characters such as U+2028, which are legal inside titles and content.
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise NoteFormatError("Missing front matter (the first line must be ---)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise NoteFormatError("Front matter is not closed with ---") from exc

    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, raw = line.partition(":")
        if not sep:
            raise NoteFormatError(f"Invalid line in front matter: {line!r}")
        meta[key.strip().lower()] = _parse_value(raw)

    note_id = meta.get("id") or fallback_id
    if not note_id:
        raise NoteFormatError("Missing id")
    scope = (meta.get("scope") or "").lower()
    if scope not in SCOPES:
        raise NoteFormatError(f"Invalid scope: {scope!r}")
    if scope == REPO:
        repo = normalize_repo(meta.get("repo"))
    elif scope == OWNER:
        repo = normalize_owner(meta.get("repo"))
    else:
        repo = None
    if scope != SHARED and not repo:
        raise NoteFormatError(f"Note with scope {scope} is missing a valid repo")

    try:
        origin = normalize_repo(meta.get("origin"))
    except ValueError:
        origin = None

    content = "\n".join(lines[end + 1 :]).strip("\n")
    return Note(
        id=validate_id(note_id),
        title=meta.get("title") or "",
        content=content,
        scope=scope,
        repo=repo,
        source=meta.get("source") or None,
        created=meta.get("created", ""),
        updated=meta.get("updated", ""),
        origin=origin,
        auto=meta.get("auto", "").strip().lower() in ("true", "yes", "1"),
        tags=normalize_tags(meta.get("tags")),
        confirmed=meta.get("confirmed", ""),
        version=version,
    )
