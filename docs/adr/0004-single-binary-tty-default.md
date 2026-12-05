# 4. One binary; help in a terminal, MCP server otherwise

Status: accepted

## Context

The same tool is an MCP server, a hook runner and a maintenance CLI. Separate binaries would mean separate install paths in VS Code, hook files and docs. Running the server in a terminal by mistake hangs silently waiting for JSON-RPC.

## Decision

`sporfavn` is the only entry point. With no arguments it serves MCP over stdio when stdin is not a terminal, and shows help when it is. `--serve` forces the server; `--hook NAME` runs a hook; other flags are maintenance commands.

## Consequences

- `mcp.json` and hook files point at the same binary.
- Heavy imports (`mcp`) happen only on the server path.
