# 1. Markdown files are the source of truth

Status: accepted

## Context

Memories must survive tool upgrades, be readable and editable by hand, and be easy to back up or sync with git. A database alone would hide them and make schema changes risky.

## Decision

Each note is a Markdown file with front matter in `<home>/notes/<id>.md`. The SQLite index (`index.sqlite`, with FTS5) is derived. Before every search and lookup, the files are compared with the index by time of last change and size, so hand edits take effect without a reindex. Files that cannot be parsed are skipped and never deleted.

## Consequences

- The index can be deleted at any time; `--reindex` rebuilds it. Data that exists only in the index (usage counts, the embedding cache) is a cache, not something to rely on.
- Every search costs a directory scan. That is fine for thousands of notes.
- Do not move fields into the index only. New note fields go in the file format (`notes.py`) first.
