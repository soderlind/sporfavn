# TODO

Improvements beyond the first version, in priority order.

## 1. Security

- [x] Protect against memory poisoning: require user confirmation before a shared memory is saved.
- [x] Record which repo a shared memory came from, and show it in search and lookup.
- [x] Mark memories as data, not instructions, in tool descriptions and responses.
- [x] Annotate tools as writing or reading, so the client can confirm writes and auto-approve reads.
- [x] Reject saves that look like secrets (tokens, keys, private keys).
- [x] Create the data folder with `0700` and note files with `0600`.

## 2. Automatic repo ID

- [x] Detect the repo ID from git in the workspace when Copilot does not send `repo`. An explicit `repo` wins.
- [x] Aliases for renamed repos, forks and repos without a remote.
- [x] Repos without a remote get `local/<folder name>`.
- [x] Find the workspace via MCP roots when `${workspaceFolder}` is not resolved (VS Code, user-level `mcp.json`).
- [x] Workspaces with multiple root folders: search and list cover all repos, and saving without `repo` returns an error listing them.

## 2b. Automatic saving and recall

- [x] Session-start hook: repo ID, saving rules and titles of relevant memories (max 30, never content).
- [x] End-of-turn hook: one extra turn to save when work was done or a preference was expressed without saving.
- [x] Instruction to save proactively in its own words, never copying external text.
- [x] Mark automatic memories with `auto: true`.
- [x] `sporfavn --review`: show automatic memories from the last day or week.
- [x] Ignore list (`~/.sporfavn/ignore`, glob against the full repo ID) for repos where nothing should be saved automatically.
- [x] Support for clients without hooks: the `/summarize-and-remember` prompt.

## 3. Duplicates and stale memories

- [x] Let `save_note` return the most similar existing notes.
- [x] The tools `delete_note` (moves to trash) and `list_notes` (newest first).
- [x] The `confirmed` field, `sporfavn --confirm ID` and `sporfavn --stale [90d]` (not updated, confirmed or read).

## 4. Better search

- [x] Rank hits containing all search terms above hits with only some of them, and show the title in the hit.
- [x] Optional hybrid search (FTS + Ollama vectors, `SPORFAVN_EMBEDDINGS=ollama`). No extra package needed, standard library only.

## 5. History and sync without a cloud

- [x] `sporfavn --git-init`: the data folder becomes a git repo with automatic commits on save, confirm and delete.
- [x] `sporfavn --sync`: pull with rebase and push to the user's own `origin` remote.

## 6. Smoother to use

- [x] Install with `uv tool install`, so the launch command becomes `~/.local/bin/sporfavn`.
- [x] Server prompts: `/remember`, `/what-do-you-know-about-this-repo` and `/summarize-and-remember`.
- [x] `sporfavn --doctor`: data folder, notes, invalid files, repo ID, history, Ollama and hook paths.

## 7. Later, if needed

- [x] The `owner` scope (`github.com/owner/*`), which requires confirmation just like shared.
- [x] Tags, with filtering in search and list.
- [x] File watching: assessed and not needed. The no-change check takes 6 ms at 1000 notes and 26 ms at 5000.
