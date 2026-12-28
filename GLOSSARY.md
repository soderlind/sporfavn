# Glossary

Domain terms used in the code, docs and reviews. One term, one meaning.

**Note**: one Markdown file with frontmatter in `<home>/notes/<id>.md`. The files are the source of truth; the SQLite index is derived from them. _Same as_: memory (the word used toward the user and Copilot).

**Home**: the data folder, `~/.sporfavn` or `$SPORFAVN_HOME`.

**Scope**: who can see a note.
- `repo`: one repository.
- `owner`: every repository under the same owner, e.g. `github.com/owner/*`.
- `shared`: every repository.

**Repo ID**: a normalized, host-qualified repository name such as `github.com/owner/repo`, or `local/<folder>` for a repository without a remote.

**Alias**: an entry in `<home>/aliases.json` mapping an old repo ID to a new one, for renamed or moved repositories.

**Canonical repo ID**: a repo ID after following aliases. Every comparison uses the canonical form.

**Workspace repo**: the repo ID of a folder open in the client. A workspace with several root folders can have several.

**Visible**: a note is visible to a set of repo IDs if it is shared, its repo is in the set, or it is an owner note whose owner matches one of them.

**Origin**: the repository an `owner` or `shared` note was saved from.

**Auto note**: a note Copilot saved on its own initiative (`auto: true`), as opposed to one the user asked for.

**Ignored repo**: a repository matched by a pattern in `<home>/ignore`. Copilot does not save auto notes there.

**Save policy**: the rules for when Copilot may save on its own, which saves and deletions need the user's confirmation (owner and shared), and the text that tells the agent so. Implemented by `SavePolicy` in `src/sporfavn/policy.py`.

**Ranker**: what orders search hits beyond full-text matching. Today only hybrid ranking with embeddings from a local Ollama.

**Version**: a copy of a note as it was before an update, in `<home>/versions/`.

**Trash**: `<home>/trash/`, where deleted notes are moved. Nothing is deleted for good.
