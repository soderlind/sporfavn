"""Memories stored as Markdown files, with SQLite FTS5 as a derived search index.

The files in `<home>/notes/` are the source of truth. The index (`<home>/index.sqlite`)
can be deleted at any time and rebuilt from the files. Before every search and
lookup, the files are compared with the index (time of last change and size), so hand-edited,
new and deleted files are picked up without a separate reindex.

`<home>/aliases.json` maps old repo IDs to new ones, for example after a
rename, a fork, or when a local repository gets a remote. When the file changes,
the index is rebuilt.

Before a note is updated, the old file is copied to `<home>/versions/`.
Deleted notes are moved to `<home>/trash/`. When Copilot may save on its own
(`<home>/ignore`) is decided by the save policy in `policy.py`, not here.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sporfavn import history
from sporfavn.guard import find_secret
from sporfavn.notes import (
    OWNER,
    REPO,
    SCOPES,
    SHARED,
    Note,
    NoteFormatError,
    new_id,
    normalize_tags,
    now_iso,
    parse,
    render,
    text_version,
    validate_id,
)
from sporfavn.ranking import HybridRanker, VectorCache
from sporfavn.repo import Aliases, RepoIds, Repos, owner_of

ENV_HOME = "SPORFAVN_HOME"
SCHEMA_VERSION = "5"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id        TEXT PRIMARY KEY,
    mtime_ns  INTEGER NOT NULL,
    ctime_ns  INTEGER,
    size      INTEGER NOT NULL,
    ok        INTEGER NOT NULL,
    scope     TEXT,
    repo      TEXT,
    origin    TEXT,
    source    TEXT,
    auto      INTEGER NOT NULL DEFAULT 0,
    tags      TEXT,
    title     TEXT,
    updated   TEXT,
    confirmed TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    id UNINDEXED,
    title,
    content,
    tags,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS vectors (
    id   TEXT PRIMARY KEY,
    hash TEXT NOT NULL,
    vec  BLOB NOT NULL
);
-- When a note was last read. Survives reindexing, but not deletion of the index file.
CREATE TABLE IF NOT EXISTS usage (
    id        TEXT PRIMARY KEY,
    last_used TEXT NOT NULL
);
"""

_VISIBLE = """(f.scope = 'shared'
    OR (f.scope = 'repo' AND f.repo IN (SELECT value FROM json_each(:repos)))
    OR (f.scope = 'owner' AND EXISTS (
        SELECT 1 FROM json_each(:repos) r
        WHERE substr(r.value, 1, length(f.repo) - 1) = substr(f.repo, 1, length(f.repo) - 1))))"""
_TAGGED = "(:tag IS NULL OR instr(f.tags, ',' || :tag || ',') > 0)"
_SUMMARY = "f.id, f.title, f.scope, f.repo, f.origin, f.auto, f.updated, f.tags, f.confirmed"
_MAX_CANDIDATES = 200
_CHANGED = "Note {} was changed in the meantime, so nothing was done. Read it with get_note and try again."


def _parse_time(value: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _stamp(st: os.stat_result) -> tuple[int, int, int]:
    """Changes whenever the file does. ctime also covers chmod, so a file that becomes unreadable is noticed."""
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _tags_column(tags: list[str]) -> str | None:
    return "," + ",".join(tags) + "," if tags else None


def _tags_list(column: str | None) -> list[str]:
    return [t for t in (column or "").split(",") if t]


def default_home() -> Path:
    override = os.environ.get(ENV_HOME)
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".sporfavn"


@dataclass
class SearchHit:
    id: str
    title: str
    scope: str
    repo: str | None
    origin: str | None
    source: str | None
    snippet: str
    auto: bool = False
    tags: list[str] = field(default_factory=list)
    # Number of search terms that matched, used for ranking and for finding similar notes.
    matched: int = 0


@dataclass
class NoteSummary:
    id: str
    title: str
    scope: str
    repo: str | None
    origin: str | None
    auto: bool
    updated: str | None
    tags: list[str] = field(default_factory=list)
    confirmed: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> NoteSummary:
        data = {k: row[k] for k in row.keys() if k in cls.__dataclass_fields__}
        return cls(**{**data, "auto": bool(row["auto"]), "tags": _tags_list(row["tags"])})


@dataclass
class SyncReport:
    indexed: int
    removed: int
    invalid: list[str]
    total: int
    # File names that never got as far as the index: not a valid note ID, or a dangling link.
    skipped: list[str] = field(default_factory=list)


class NoteNotFound(LookupError):
    pass


class NoteChanged(ValueError):
    pass


class Store:
    def __init__(self, home: Path | str | None = None) -> None:
        self.home = Path(home).expanduser().resolve() if home else default_home()
        self.notes_dir = self.home / "notes"
        self.db_path = self.home / "index.sqlite"
        self.repos = RepoIds(self.home)
        self.trash_dir = self.home / "trash"
        self.versions_dir = self.home / "versions"
        self.ranker = HybridRanker.from_env()
        # New folders and files are readable only by the user. Existing folders
        # (e.g. a SPORFAVN_HOME the user created) are left alone.
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.notes_dir.mkdir(mode=0o700, exist_ok=True)
        new_db = not self.db_path.exists()
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)
            row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
            if row is None or row["value"] != SCHEMA_VERSION:
                self._reset(db)
        if new_db:
            os.chmod(self.db_path, 0o600)

    def _connect(self) -> sqlite3.Connection:
        # Several VS Code windows can each run a server process against the same index.
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @contextmanager
    def _lock(self) -> Iterator[None]:
        """Hold the notes still between a check and a write, across threads and server processes.

        An empty SQLite file is used because it works on every platform and is released if the process dies.
        """
        with closing(sqlite3.connect(f"{self.db_path}.lock", timeout=10, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")
            yield

    def _require_unchanged(self, note: Note) -> None:
        """Call with the lock held, right before replacing or moving the file `note` was read from."""
        try:
            text = self.path_for(note.id).read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise NoteNotFound(f"Note {note.id} not found in this scope") from exc
        if text_version(text) != note.version:
            raise NoteChanged(_CHANGED.format(note.id))

    def _reset(self, db: sqlite3.Connection) -> None:
        db.executescript(
            "DROP TABLE IF EXISTS meta; DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS notes_fts;"
            "DROP TABLE IF EXISTS vectors;" + _SCHEMA
        )
        db.execute("INSERT INTO meta (key, value) VALUES ('schema', ?)", (SCHEMA_VERSION,))

    def path_for(self, note_id: str) -> Path:
        return self.notes_dir / f"{validate_id(note_id)}.md"

    def _scope_params(self, repos: Repos, tag: str | None = None) -> dict[str, str | None]:
        tags = normalize_tags(tag) if tag else []
        return {"repos": json.dumps(self.repos.canonical_all(repos)), "tag": tags[0] if tags else None}

    # --- Index ----------------------------------------------------------

    def sync(self) -> SyncReport:
        on_disk: dict[str, os.stat_result] = {}
        skipped: list[str] = []
        for path in self.notes_dir.glob("*.md"):
            try:
                note_id = validate_id(path.stem)
            except ValueError:
                print(f"sporfavn: skipping file with invalid name: {path.name}", file=sys.stderr)
                skipped.append(path.name)
                continue
            try:
                on_disk[note_id] = path.stat()
            except OSError as exc:
                # Just deleted by another process. A dangling link, on the other hand, is still there.
                if isinstance(exc, FileNotFoundError) and not os.path.lexists(path):
                    continue
                print(f"sporfavn: cannot read {path}: {exc}", file=sys.stderr)
                skipped.append(path.name)

        aliases = self.repos.aliases()
        indexed = removed = 0
        invalid: list[str] = []
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT value FROM meta WHERE key = 'aliases'").fetchone()
                if (row["value"] if row else "") != aliases.raw:
                    db.execute("DELETE FROM files")
                    db.execute("DELETE FROM notes_fts")
                    db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('aliases', ?)", (aliases.raw,))

                known = {
                    row["id"]: ((row["mtime_ns"], row["ctime_ns"], row["size"]), row["ok"])
                    for row in db.execute("SELECT id, mtime_ns, ctime_ns, size, ok FROM files")
                }
                for note_id in known.keys() - on_disk.keys():
                    self._unindex(db, note_id)
                    removed += 1
                for note_id, st in on_disk.items():
                    prev = known.get(note_id)
                    if prev and prev[0] == _stamp(st):
                        if not prev[1]:
                            invalid.append(note_id)
                        continue
                    if self._index_file(db, note_id, st, aliases):
                        indexed += 1
                    else:
                        invalid.append(note_id)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return SyncReport(indexed=indexed, removed=removed, invalid=sorted(invalid), total=len(on_disk), skipped=sorted(skipped))

    def rebuild(self) -> SyncReport:
        """Throw away the whole index and rebuild it from the files."""
        with closing(self._connect()) as db:
            self._reset(db)
        return self.sync()

    def _unindex(self, db: sqlite3.Connection, note_id: str) -> None:
        db.execute("DELETE FROM files WHERE id = ?", (note_id,))
        db.execute("DELETE FROM notes_fts WHERE id = ?", (note_id,))

    def _index_file(
        self, db: sqlite3.Connection, note_id: str, st: os.stat_result, aliases: Aliases
    ) -> bool:
        self._unindex(db, note_id)
        path = self.notes_dir / f"{note_id}.md"
        try:
            note = parse(path.read_text(encoding="utf-8"), fallback_id=note_id)
        except OSError as exc:
            # Not recorded in the index, so it is tried again next time.
            print(f"sporfavn: cannot read {path}: {exc}", file=sys.stderr)
            return False
        except (NoteFormatError, ValueError, UnicodeDecodeError) as exc:
            print(f"sporfavn: cannot read {path}: {exc}", file=sys.stderr)
            db.execute(
                "INSERT INTO files (id, mtime_ns, ctime_ns, size, ok) VALUES (?, ?, ?, ?, 0)",
                (note_id, *_stamp(st)),
            )
            return False
        repo = aliases.resolve(note.repo) if note.scope == REPO else note.repo
        db.execute(
            "INSERT INTO files (id, mtime_ns, ctime_ns, size, ok, scope, repo, origin, source, auto, tags, title, updated,"
            " confirmed) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                note_id,
                *_stamp(st),
                note.scope,
                repo,
                note.origin,
                note.source,
                int(note.auto),
                _tags_column(note.tags),
                note.title,
                note.updated,
                note.confirmed or None,
            ),
        )
        db.execute(
            "INSERT INTO notes_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
            (note_id, note.title, note.content, " ".join(note.tags)),
        )
        return True

    # --- Operations -----------------------------------------------------

    def save(
        self,
        *,
        title: str,
        content: str,
        repo: str | None = None,
        scope: str | None = None,
        source: str | None = None,
        note_id: str | None = None,
        auto: bool = False,
        tags: list[str] | str | None = None,
        dry_run: bool = False,
        expected_version: str | None = None,
    ) -> Note:
        """Save a note. With `dry_run`, everything is validated but nothing is written.

        `repo` is the repository the memory comes from. For `owner`, `github.com/owner/*` is derived from it.
        On update, `scope`, `source` and `tags` are kept when they are None. New notes default to the `repo` scope.
        An update raises NoteChanged if the note is no longer at `expected_version`, or changes while saving.
        """
        title = title.strip()
        if not title:
            raise ValueError("title cannot be empty")
        if not content.strip():
            raise ValueError("content cannot be empty")
        repo = self.repos.canonical(repo)
        existing = self.get(note_id, repo=repo, track=False) if note_id else None
        if existing and expected_version and existing.version != expected_version:
            raise NoteChanged(_CHANGED.format(existing.id))
        if scope is None:
            scope = existing.scope if existing else REPO
        scope = scope.strip().lower()
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}")
        if scope in (REPO, OWNER) and not repo:
            raise ValueError(
                f"A {scope} note requires a repo ID (e.g. github.com/owner/repo). "
                "Use scope='shared' for shared memories."
            )
        owner = owner_of(repo) if scope == OWNER else None
        if owner and existing and existing.scope == OWNER:
            owner = existing.repo  # e.g. gitlab.com/group/* must not shrink when updated from gitlab.com/group/sub/app
        if scope == OWNER and not owner:
            raise ValueError(f"The repository {repo} has no owner to share with. Use scope='repo' or 'shared'.")
        clean_tags = normalize_tags(tags) if tags is not None else None
        if source is None and existing:
            source = existing.source
        source = (source or "").strip() or None
        secret = find_secret(title, content, source, " ".join(clean_tags or []))
        if secret:
            raise ValueError(
                f"The note appears to contain a secret ({secret}) and was not saved. "
                "Remove the value and save only where the secret is kept, not the secret itself."
            )

        created = now_iso()
        confirmed = ""
        if existing:
            note_id, created, confirmed = existing.id, existing.created or created, existing.confirmed
            if clean_tags is None:
                clean_tags = existing.tags
        elif dry_run:
            note_id = "new"
        else:
            note_id = new_id()
            while self.path_for(note_id).exists():
                note_id = new_id()

        note = Note(
            id=note_id,
            title=title,
            content=content,
            scope=scope,
            repo=repo if scope == REPO else owner,
            source=source,
            created=created,
            updated=now_iso(),
            origin=(repo or (existing.origin if existing else None)) if scope != REPO else None,
            auto=auto,
            tags=clean_tags or [],
            confirmed=confirmed,
        )
        if not dry_run:
            with self._lock():
                if existing:
                    self._require_unchanged(existing)
                    self._keep_version(existing.id)
                self._write(note)
            self.sync()
            history.commit(self.home, f"{'Update' if existing else 'Save'} {note.id}: {note.title}")
        return note

    def delete(self, note_id: str, repo: Repos = None, expected_version: str | None = None) -> Note:
        """Move a visible note to the trash (`<home>/trash/`) so it can be restored.

        Raises NoteChanged if the note is no longer at `expected_version`, or changes while deleting.
        """
        note = self.get(note_id, repo=repo, track=False)
        if expected_version and note.version != expected_version:
            raise NoteChanged(_CHANGED.format(note.id))
        self.trash_dir.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        with self._lock():
            self._require_unchanged(note)
            os.replace(self.path_for(note.id), self.trash_dir / f"{note.id}-{stamp}.md")
        self.sync()
        history.commit(self.home, f"Delete {note.id}: {note.title}")
        return note

    def confirm(self, note_id: str) -> Note:
        """Record that the user has confirmed the memory is still correct. Does not change `updated`."""
        note_id = validate_id(note_id)
        path = self.path_for(note_id)
        with self._lock():
            try:
                note = parse(path.read_text(encoding="utf-8"), fallback_id=note_id)
            except FileNotFoundError as exc:
                raise NoteNotFound(f"Note {note_id} not found") from exc
            note.id = note_id
            note.confirmed = now_iso()
            self._write(note)
        self.sync()
        history.commit(self.home, f"Confirm {note.id}: {note.title}")
        return note

    def _keep_version(self, note_id: str) -> None:
        """Copy the note as it is now, so an update never loses anything. Call with the lock held."""
        self.versions_dir.mkdir(mode=0o700, exist_ok=True)
        # Git history would otherwise store everything twice, and sync it. Checked every time, since the
        # file can be missing or empty after an interrupted update.
        ignore = self.versions_dir / ".gitignore"
        if not ignore.exists() or not ignore.stat().st_size:
            ignore.write_text("*\n", encoding="utf-8")
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
        shutil.copy2(self.path_for(note_id), self.versions_dir / f"{note_id}-{stamp}.md")

    def versions(self, note_id: str) -> list[Path]:
        """Earlier versions of a note, newest first."""
        found = self.versions_dir.glob(f"{validate_id(note_id)}-*.md")
        # IDs can contain hyphens, so `my-note-*` also finds versions of `my-note-2`.
        return sorted((p for p in found if p.stem.rpartition("-")[0] == validate_id(note_id)), reverse=True)

    def _write(self, note: Note) -> None:
        path = self.path_for(note.id)
        tmp = path.with_suffix(".md.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(render(note))
        os.replace(tmp, path)

    def search(
        self, query: str, repo: Repos = None, limit: int = 10, tag: str | None = None, semantic: bool = True
    ) -> list[SearchHit]:
        """Search visible notes. Hits matching more of the search terms rank first, then BM25.

        With Ollama turned on, semantic hits are merged in with reciprocal rank fusion.
        """
        terms = list(dict.fromkeys(t.lower() for t in re.findall(r"\w+", query)))
        if not terms:
            raise ValueError("The query must contain at least one word")
        limit = max(1, min(int(limit), 50))
        params = self._scope_params(repo, tag)
        self.sync()
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT f.id, f.title, f.scope, f.repo, f.origin, f.source, f.auto, f.tags,
                       snippet(notes_fts, 2, '«', '»', '…', 24) AS snippet
                FROM notes_fts JOIN files f ON f.id = notes_fts.id
                WHERE notes_fts MATCH :q AND f.ok = 1 AND {_VISIBLE} AND {_TAGGED}
                ORDER BY bm25(notes_fts, 0.0, 5.0, 1.0, 3.0)
                LIMIT {_MAX_CANDIDATES}
                """,
                {**params, "q": " OR ".join(f'"{t}"*' for t in terms)},
            ).fetchall()
            ids = [row["id"] for row in rows]
            matched = dict.fromkeys(ids, 0)
            if len(terms) > 1 and ids:
                for term in terms:
                    for (hit_id,) in db.execute(
                        "SELECT id FROM notes_fts WHERE notes_fts MATCH ?", (f'"{term}"*',)
                    ):
                        if hit_id in matched:
                            matched[hit_id] += 1
            else:
                matched = dict.fromkeys(ids, 1)
        hits = [
            SearchHit(
                **{**dict(row), "auto": bool(row["auto"]), "tags": _tags_list(row["tags"]), "matched": matched[row["id"]]}
            )
            for row in rows
        ]
        hits.sort(key=lambda h: -h.matched)  # stable: BM25 order is kept among equal counts
        if semantic and self.ranker is not None:
            hits = self._hybrid(query, hits, params)
        return hits[:limit]

    def _hybrid(self, query: str, hits: list[SearchHit], params: dict[str, str | None]) -> list[SearchHit]:
        assert self.ranker is not None
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT f.id, f.title, f.scope, f.repo, f.origin, f.source, f.auto, f.tags, n.content
                FROM files f JOIN notes_fts n ON n.id = f.id
                WHERE f.ok = 1 AND {_VISIBLE} AND {_TAGGED}
                """,
                params,
            ).fetchall()
            texts = {row["id"]: f"{row['title']}\n{row['content']}" for row in rows}
            order = self.ranker.rank(query, [h.id for h in hits], texts, VectorCache(db))
        if order is None:
            return hits
        by_id = {row["id"]: row for row in rows}
        known = {h.id: h for h in hits}
        for note_id in order:
            if note_id not in known:
                row = by_id[note_id]
                content = " ".join(row["content"].split())
                known[note_id] = SearchHit(
                    id=note_id,
                    title=row["title"],
                    scope=row["scope"],
                    repo=row["repo"],
                    origin=row["origin"],
                    source=row["source"],
                    snippet=content[:160] + ("…" if len(content) > 160 else ""),
                    auto=bool(row["auto"]),
                    tags=_tags_list(row["tags"]),
                )
        return [known[note_id] for note_id in order]

    def similar(self, title: str, repo: Repos = None, exclude: str | None = None, limit: int = 3) -> list[SearchHit]:
        """Visible notes sharing words with the title (at least half for long titles), to avoid duplicates."""
        # Short words such as "a" and "of" only add noise.
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w+", title) if len(w) >= 3))
        if not words:
            return []
        need = 1 if len(words) <= 3 else math.ceil(len(words) / 2)
        hits = self.search(" ".join(words), repo=repo, limit=50, semantic=False)
        return [h for h in hits if h.id != exclude and h.matched >= need][:limit]

    def recent(
        self, repo: Repos = None, limit: int = 30, offset: int = 0, tag: str | None = None
    ) -> list[NoteSummary]:
        """Visible notes, most recently updated first."""
        self.sync()
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT {_SUMMARY}
                FROM files f WHERE f.ok = 1 AND {_VISIBLE} AND {_TAGGED}
                ORDER BY f.updated DESC, f.id
                LIMIT :limit OFFSET :offset
                """,
                {**self._scope_params(repo, tag), "limit": max(1, int(limit)), "offset": max(0, int(offset))},
            ).fetchall()
        return [NoteSummary.from_row(row) for row in rows]

    def _all(self, where: str = "1") -> list[sqlite3.Row]:
        self.sync()
        with closing(self._connect()) as db:
            return db.execute(
                f"SELECT {_SUMMARY}, u.last_used FROM files f LEFT JOIN usage u ON u.id = f.id"
                f" WHERE f.ok = 1 AND {where}"
            ).fetchall()

    def auto_since(self, since: datetime) -> list[NoteSummary]:
        """Automatically saved notes in all repositories, updated after `since`, most recent first.

        For review by the user, not the agent: not limited to one repository.
        """
        found: list[tuple[datetime, NoteSummary]] = []
        for row in self._all("f.auto = 1"):
            updated = _parse_time(row["updated"])
            if updated is not None and updated >= since:
                found.append((updated, NoteSummary.from_row(row)))
        found.sort(key=lambda item: (item[0], item[1].id), reverse=True)
        return [note for _, note in found]

    def stale(self, before: datetime) -> list[tuple[NoteSummary, datetime | None]]:
        """Notes in all repositories not updated, confirmed or read since `before`, oldest first."""
        found: list[tuple[NoteSummary, datetime | None]] = []
        for row in self._all():
            seen = [t for t in map(_parse_time, (row["updated"], row["confirmed"], row["last_used"])) if t]
            last = max(seen) if seen else None
            if last is None or last < before:
                found.append((NoteSummary.from_row(row), last))
        found.sort(key=lambda item: (item[1] is not None, item[1] or datetime.min, item[0].id))
        return found

    def get(self, note_id: str, repo: Repos = None, track: bool = True) -> Note:
        note_id = validate_id(note_id)
        self.sync()
        with closing(self._connect()) as db:
            row = db.execute(
                f"SELECT f.repo FROM files f WHERE f.id = :id AND f.ok = 1 AND {_VISIBLE}",
                {**self._scope_params(repo), "id": note_id},
            ).fetchone()
            if row is not None and track:
                db.execute(
                    "INSERT INTO usage (id, last_used) VALUES (?, ?)"
                    " ON CONFLICT(id) DO UPDATE SET last_used = excluded.last_used",
                    (note_id, now_iso()),
                )
        if row is None:
            # Same answer for "does not exist" and "belongs to another repository".
            raise NoteNotFound(f"Note {note_id} not found in this scope")
        try:
            text = self.path_for(note_id).read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise NoteNotFound(f"Note {note_id} not found in this scope") from exc
        note = parse(text, fallback_id=note_id)
        # The file name is authoritative if the id field was hand-edited to something else.
        note.id = note_id
        note.repo = row["repo"]
        return note


__all__ = ["Store", "SearchHit", "NoteSummary", "SyncReport", "NoteNotFound", "NoteChanged", "SHARED", "REPO", "OWNER", "Repos", "default_home"]
