# 3. Copilot hooks drive automatic recall and saving

Status: accepted

## Context

Instructions alone did not make agents search or save memories reliably. Copilot supports hooks that run at session start and when a turn ends.

## Decision

`sporfavn --hook session-start` adds the save rules and the titles (never the contents) of visible notes to the context. `sporfavn --hook stop` reads the transcript and blocks the end of a turn once, with a reminder to save, when the turn did work or stated a preference without saving. Hooks never fail the turn and do not import `mcp`, so they start fast.

## Consequences

- Titles in the context are quoted and flattened to one line, so a title cannot inject instructions.
- The stop hook allows the turn to end after one forced round (`stop_hook_active`), so it cannot loop.
- Repos listed in `<home>/ignore` get no save prompts.
