# Architecture

Sporfavn is a local MCP server that gives Copilot and Claude Code memory across repositories. Notes are Markdown files on disk; a SQLite index makes them searchable. One binary (`sporfavn`) serves MCP over stdio, runs the hooks and offers maintenance commands.

Domain terms (note, scope, repo ID, alias, visible, save policy, ranker, …) are defined in [GLOSSARY.md](../GLOSSARY.md). Decisions are recorded in [adr/](adr/).

## Modules

```mermaid
flowchart TD
    cli[cli.py<br/>entry point, maintenance] --> server[server.py<br/>MCP tools and prompts]
    cli --> hooks[hooks.py<br/>session-start, prompt, stop]
    cli --> store
    server --> store[store.py<br/>files + index]
    server --> policy[policy.py<br/>save policy]
    hooks --> store
    hooks --> policy
    policy --> store
    store --> repo[repo.py<br/>repo IDs, aliases]
    store --> notes[notes.py<br/>file format, scopes]
    store --> ranking[ranking.py<br/>hybrid ranker]
    store --> guard[guard.py<br/>secret check]
    store --> history[history.py<br/>git history]
    notes --> repo
```

| Module | Owns | Interface |
|---|---|---|
| `cli.py` | Argument parsing, `--doctor`, `--review`, `--stale`, `--confirm`, `--versions`, `--reindex`, `--git-init`, `--sync`. Help in a terminal, MCP server otherwise. | `main(argv)` |
| `server.py` | MCP tools (`save_note`, `search_notes`, `get_note`, `list_notes`, `delete_note`), prompts, elicitation for cross-repo saves and deletions, the workspace repo from `SPORFAVN_WORKSPACE` or client roots. | `build_server(store, workspace_repo, policy) -> MCPServer`, `WorkspaceRepo` |
| `hooks.py` | Session context (titles only), a model-only reminder and an optional Copilot stop hook. Never imports `mcp`; returns `{}` on error. | `run(name, stdin, stdout, store)` |
| `policy.py` | When Copilot may save on its own (`<home>/ignore`), which scopes need confirmation, and the rule text given to agents. | `SavePolicy(store, confirm_shared)` |
| `store.py` | Notes on disk, the derived index, visibility, search, trash, usage counts. | `Store(home)`: `save`, `get`, `search`, `similar`, `recent`, `delete`, `confirm`, `sync`, `rebuild`, … |
| `repo.py` | Normalizing repo IDs, detecting them with git, aliases, picking the repo for a tool call. | `RepoIds(home, git)`: `canonical`, `detect`, `for_tool`, `for_save`; `normalize_repo` |
| `ranking.py` | Optional semantic ranking with Ollama embeddings, cached in the index, merged with reciprocal rank fusion. | `HybridRanker(embedder).rank(query, ranked, texts, cache)` |
| `notes.py` | The note file format (front matter + Markdown), IDs, scopes, tags. | `Note`, `render`, `parse`, `SHARED`/`OWNER`/`REPO` |
| `guard.py` | Rejecting content that looks like secrets. | `find_secret(*texts)` |
| `history.py` | Optional git history of the data folder. | `init`, `commit`, `sync` |

## Persistence

Everything lives in the data folder (`SPORFAVN_HOME`, default `~/.sporfavn`, mode 700):

| Path | Role | Can be deleted? |
|---|---|---|
| `notes/<id>.md` | **Source of truth.** One file per note. | No |
| `index.sqlite` | Derived: `files` (metadata), `notes_fts` (FTS5), `vectors` (embedding cache), `usage` (read counts), `meta`. | Yes, it is rebuilt from the files. Usage counts are lost. |
| `aliases.json` | Old repo ID → new repo ID. A change rebuilds the index. | Yes |
| `ignore` | Repo patterns where Copilot may not save on its own. | Yes |
| `trash/` | Deleted notes. | Yes |
| `versions/` | The file as it was before each update, `<id>-<time>.md`. Kept out of git history, to avoid storing everything twice. | Yes |
| `.git/` | Optional history (`--git-init`). | Yes |

## Flows

**Search** (`search_notes`):
1. `server` resolves the repos with `RepoIds.for_tool` (explicit repo, else the workspace repos), canonicalized through aliases.
2. `Store.search` calls `sync`, which compares files with the index (mtime, ctime and size; ctime also changes on chmod) and re-indexes changed ones.
3. FTS5 finds candidates among **visible** notes (shared, owner of the repo, or the repo itself). Notes matching more terms rank first, then BM25.
4. With a ranker, `HybridRanker.rank` merges semantic matches in. If Ollama does not respond, full-text order is kept.

**Save** (`save_note`):
1. `RepoIds.for_save` picks the repo; several workspace repos without an explicit one is an error, unless the scope is shared.
2. `SavePolicy.skips` drops automatic saves in ignored repos (reply `status: ignored`).
3. `Store.save(dry_run=True)` validates everything, including secrets, *before* the user is asked. On update it also fills in an omitted `scope`, `source` and `tags` from the existing note, so step 4 sees the real scope.
4. `SavePolicy.needs_confirmation`: shared and owner saves are confirmed with elicitation. So is an update that limits a shared or owner note to one repo. Without elicitation support they are refused, unless `SPORFAVN_CONFIRM_SHARED=off`. `delete_note` follows the same rule.
5. `Store.save` gets the settled scope and the version of the note that was checked. Under a lock shared by all server processes, it refuses to write if the note has changed, and copies the old file to `versions/`. It writes the file atomically, indexes it and commits to history if enabled. The reply lists similar notes. For a new note it adds `RESOLVE_SIMILAR` from `policy.py`, which tells the agent how to settle duplicates and contradictions.

**Hooks**: `_claude_event` matches the expected `hook_event_name` without a `timestamp`. Copilot's PascalCase events also send `hook_event_name`, but include a timestamp. Claude Code receives context inside `hookSpecificOutput` with `hookEventName` and `additionalContext`.

1. `session-start` returns the repo ID, silent save rules and visible note titles as top-level `additionalContext` for Copilot or nested context for Claude Code (`SessionStart`).
2. `prompt` requires a Git worktree and a nonempty prompt. `SavePolicy` checks aliases and ignore patterns without opening SQLite. Copilot's `userPromptTransformed` gets `modifiedTransformedPrompt`: the original `transformedPrompt` plus the reminder. Claude Code's `UserPromptSubmit` checks `prompt` but returns just the reminder as context. Neither reads the transcript nor queues a message.
3. `stop` returns `{}` for Claude Code without reading the transcript. In Copilot it is an opt-in alternative that reads the transcript and blocks once when the last turn did work (or stated a preference) without saving. Its reason can appear as a user message. The reminder and `/summarize-and-remember` both instruct the agent to end without a reply.

## Invariants

| Invariant | Enforced in |
|---|---|
| Files are the truth; the index can always be rebuilt. | `Store.sync`, `Store.rebuild` |
| A note is only visible from its own repo, its owner's repos (owner scope) or everywhere (shared). | `_VISIBLE` in `store.py` |
| Another repo cannot read, overwrite or delete a repo note. | `Store.get`/`save`/`delete` with `repo` |
| Saving, limiting or deleting a cross-repo note (shared, owner) needs the user's confirmation. | `SavePolicy.needs_confirmation`, `server.save_note`, `server.delete_note` |
| An answer only applies to the note and draft the user was asked about. | `SavePlan`, `_fingerprint`, `expected_version` in `Store.save`/`delete` |
| A note is never replaced or deleted if it changed since it was read. | `Store._lock`, `Store._require_unchanged` |
| Content that looks like a secret is never written. | `guard.find_secret` in `Store.save` |
| Hooks never fail the user's turn and never load `mcp`. | `hooks.run` catches everything; tested with `sys.modules` |
| Files that cannot be read or parsed are skipped, never deleted, and never block other notes. | `Store.sync` |
| A repo ID cannot contain line breaks, which could inject front matter fields such as `scope`. | `normalize_repo` |

## Where to make changes

| Change | Where |
|---|---|
| New MCP tool or prompt | `server.py`, tests in `tests/test_e2e.py` (in-process `Client`) |
| When Copilot may save, or confirmation rules | `policy.py` |
| Repo ID formats, aliases, which repo a call uses | `repo.py`, tests in `tests/test_repo.py` (fake `git`) |
| Search ordering or embeddings | `ranking.py`; visibility and FTS in `Store.search` |
| Note file fields | `notes.py` (`render`/`parse`) and the `files` table in `store.py` |
| Hook output | `hooks.py`, tests in `tests/test_hooks.py` |
| New secret pattern | `guard.py` |

## Testing

`uv run pytest -q` runs everything in a few seconds. `.github/workflows/test.yml` runs it on pull requests. The MCP tests run in-process (`Client(build_server(...))`) with elicitation and roots callbacks; `test_stdio_smoke` starts the real binary once. Hook tests exercise `hooks.run` and the installed CLI.

## Known gaps

- `Store.confirm` does not check scope or repo; only the CLI (`--confirm`) calls it.
- Usage counts survive `--reindex` but not deleting `index.sqlite`.
- It is not verified that Copilot sends `cwd` to the `stop` hook; without it, the ignore list is not applied there.
