# 2. Saves outside the current repo need the user's confirmation

Status: accepted

## Context

Copilot saves on its own. A wrong repo note only affects one repo, but a shared or owner note shows up in every session across many repos, and could carry a prompt injection from one repo into all others.

## Decision

Saves with scope `shared` or `owner` are confirmed by the user through MCP elicitation, after validation (so the user is never asked about a save that would fail). Clients without elicitation get an error, unless the user turns confirmation off with `SPORFAVN_CONFIRM_SHARED=off`. The rule lives in `SavePolicy.needs_confirmation`.

Amended 2026-12-26: the same rule applies to `delete_note` on shared and owner notes, and to updates that limit them to one repo. Both take the note away from every other repo, so one repo's session should not do it alone.

## Consequences

- Repo notes never ask, so automatic saving stays quiet.
- Clients without elicitation cannot save shared notes by default.
- The answer is tied to the version of the note the user was asked about. If the note changes while the form is open, the user is asked again, or the change is refused with an older MCP protocol.
- The `confirmation` value is never a tool argument; the model cannot confirm on the user's behalf.
