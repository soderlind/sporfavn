# 3. Copilot and Claude Code hooks drive automatic recall and saving

Status: accepted

## Context

Instructions alone did not make agents search or save memories reliably. The original `agentStop` reminder blocked the end of a turn. In the Copilot app this queued a visible user message and started another turn, even when there was nothing to save.

## Decision

Keep `sporfavn --hook session-start` for rules and visible note titles (never contents). Recommend `sporfavn --hook prompt` on `userPromptTransformed` instead of `agentStop`. Append one line asking the model to save lasting lessons silently before replying. Keep `sporfavn --hook stop` as an opt-in alternative. All hooks return `{}` on errors and avoid importing `mcp`.

An isolated Copilot CLI command-hook test confirmed that `modifiedTransformedPrompt` became `user.message.data.transformedContent` without changing `data.content`. With the real hook and MCP server, the agent called `save_note` before its answer without a second user message.

For [Claude Code](https://code.claude.com/docs/en/hooks), send `SessionStart` context and the `UserPromptSubmit` reminder via `hookSpecificOutput.additionalContext` instead of replacing the prompt. [Copilot's PascalCase events](https://docs.github.com/en/copilot/reference/hooks-reference) use the same `hook_event_name` values but include `timestamp`, so keep those on the Copilot path. Ignore Claude Code `Stop`: its transcript format differs, and treating an unrecognized turn as work would trigger unnecessary follow-ups.

## Consequences

- Titles in the context are quoted and flattened to one line, so a title cannot inject instructions.
- The model gets a short reminder on each eligible prompt, not a forced follow-up. Saving is still the model's decision. Clients may show tool calls and required confirmations.
- The prompt hook skips non-Git directories to avoid reminders in throwaway chat folders. Git worktrees without a remote remain eligible.
- The Copilot stop hook allows the turn to end after one forced round (`stop_hook_active`), so it cannot loop.
- Repos listed in `<home>/ignore` get no save prompts.
