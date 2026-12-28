# Changelog

All notable changes to Sporfavn are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-28

**Upgrading:**

1. Update the checkout. If you installed without `--editable`, also run `uv tool install --force .` in it.
2. Restart MCP servers that are already running.

Saves can now be rejected for password-like values that were accepted before, also when updating an old memory that contains one. Removing the value from the memory is not enough: the update keeps the old version, with the secret in it. Find the copies with `sporfavn --versions ID` and delete them. If git history is on (`--git-init`), the value is in the commits too, so replace the secret itself.

### Added

- When a new memory resembles existing ones, `save_note` tells the agent how to resolve them: combine, replace, drop or keep both. Memories the user asked for are only overruled by the user, and owner and shared memories are left alone ([#5]).
- Every update keeps the old version in `~/.sporfavn/versions/`, also without git history. `sporfavn --versions ID` lists them ([#5]).
- The secret check also catches bearer tokens, passwords in URLs, and random-looking values after words like `password=` or `api_key:` ([#5]).
- MIT license ([#5]).

## [0.2.0] - 2026-12-26

**Upgrading:** to get the quiet reminders in Copilot, replace the `agentStop` entry in `~/.copilot/hooks/sporfavn.json` with `userPromptTransformed` and change `--hook stop` to `--hook prompt` (see the [README](README.md#automatic-saving-and-recall)). Restart MCP servers that are already running. The search index is rebuilt automatically the first time.

### Added

- Claude Code support: `SessionStart` and `UserPromptSubmit` hooks that add context without extra turns ([#2]).
- `--hook prompt`, which reminds the model to save lasting lessons without showing anything in the chat. It only runs in Git worktrees and skips ignored repos ([#1]).
- `--doctor` checks Sporfavn's hooks in Claude Code's `settings.json` ([#3]).
- The secret check also recognizes GitLab, npm, PyPI and Hugging Face tokens ([#3]).
- Tests run in GitHub Actions on Python 3.10 and 3.14, on Linux and macOS ([#3]).

### Changed

- Deleting a shared or owner memory, or limiting it to one repo, must be confirmed by the user. Clients that cannot ask are refused, unless `SPORFAVN_CONFIRM_SHARED=off` ([#3]).
- `save_note` keeps `scope` and `source` when they are omitted on update, as it already did for `tags` ([#3]).
- The confirmation form says how much of a long memory is hidden, and the answer only applies to the version shown ([#3]).
- In a workspace with several repos, an existing memory can be updated without sending `repo` ([#3]).
- The `stop` hook is now an optional fallback for Copilot, because it can add a visible message and an extra turn ([#1]).
- Copilot is told never to announce or summarize memory saves ([#1]).
- `--doctor` counts files with invalid names as problems ([#3]).
- History commits are never signed, so they no longer depend on the user's git signing setup ([#3]).

### Fixed

- Updating a shared memory without `scope` no longer moves it to the current repo ([#3]).
- Two sessions changing the same memory at once no longer overwrite each other. The last one is refused and told to read the memory again ([#3]).
- Updating an owner memory from a subgroup repo no longer limits it to that subgroup ([#3]).
- An unreadable file, a folder or a dangling link in `notes/` no longer breaks every search ([#3]).
- Memories with Unicode line separators in the title can be read back after saving ([#3]).
- A prompt containing half an emoji no longer crashes the prompt hook ([#3]).
- `--sync` reports timeouts and unreachable remotes clearly ([#3]).
- `--doctor` handles hook commands with double-quoted paths ([#3]).
- `--review` no longer labels owner memories as shared ([#3]).

### Security

- Repo IDs with line breaks are rejected. They could inject `scope: shared` into a note and make it visible in every repo without the user's confirmation ([#3]).

## [0.1.0] - 2026-12-05

First version. Not tagged or published as a release.

### Added

- MCP server over stdio with the tools `save_note`, `search_notes`, `list_notes`, `get_note` and `delete_note`.
- Memories as readable Markdown files in `~/.sporfavn/notes/`, with a SQLite full-text index that can be rebuilt from the files at any time.
- The scopes `repo`, `owner` and `shared`. Saving owner and shared memories must be confirmed by the user.
- Repo detection from git, `SPORFAVN_WORKSPACE` or the client's open folders, with aliases for renamed repos.
- Copilot hooks: `session-start` for recall and `stop` for automatic saving, with an ignore list for repos where nothing should be saved automatically.
- The prompts `/remember`, `/what-do-you-know-about-this-repo` and `/summarize-and-remember`.
- Tags, similar-note suggestions, and a trash folder for deleted memories.
- A check that rejects content that looks like secrets.
- Maintenance commands: `--review`, `--stale`, `--confirm`, `--doctor`, `--reindex` and `--where`.
- Optional git history and sync of the data folder with `--git-init` and `--sync`.
- Optional semantic search with Ollama.

[Unreleased]: https://github.com/soderlind/sporfavn/compare/0.3.0...main
[0.3.0]: https://github.com/soderlind/sporfavn/compare/0.2.0...0.3.0
[0.2.0]: https://github.com/soderlind/sporfavn/compare/a22ec1a...0.2.0
[0.1.0]: https://github.com/soderlind/sporfavn/tree/a22ec1a
[#1]: https://github.com/soderlind/sporfavn/pull/1
[#2]: https://github.com/soderlind/sporfavn/pull/2
[#3]: https://github.com/soderlind/sporfavn/pull/3
[#5]: https://github.com/soderlind/sporfavn/pull/5
