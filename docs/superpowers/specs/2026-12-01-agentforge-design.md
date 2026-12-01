# AgentForge MVP design

## Intent
AgentForge is a local Windows control plane that sends independent coding tasks to OpenCode workers so Codex can focus on architecture and review. It must reduce paid-model use without inventing usage data or leaking private work to an unapproved provider.

## Goals and constraints
- Python 3.10+ with standard library only; Tkinter GUI and SQLite.
- Discover OpenCode models from the installed CLI; free models first. Paid routing remains off unless explicitly enabled, and a hard budget keeps paid models off.
- Isolate each task in a Git worktree inside the selected repository, limit concurrency to 1–5, support dependencies, retry transient failures, and record logs/usage returned by OpenCode.
- MCP over stdio exposes status, models, enqueue, pause, and stop; worker invocations disable recursive integrations.
- Never push. Reject a project unless it is a Git repository and keep generated worktrees beneath its `.agentforge` directory.
- The GUI is a compact black monochrome operations panel, not a chat interface.

## Approaches considered
1. Python stdlib, Tkinter, SQLite, and a small stdio MCP implementation: selected for low dependency count and Windows availability.
2. PySide6 plus an MCP SDK: richer UI and protocol support, but adds large dependencies and install friction.
3. A local web dashboard: easy to style, but requires an extra server/browser process.

## Architecture
`providers.py` probes installed CLIs; `routing.py` keeps deterministic tasks in scripts and high-risk decisions in Codex, then ranks free models from observed review acceptance and actual token use. `db.py` owns queue, explicit test targets, usage, and review outcomes. `orchestrator.py` runs OpenCode in scoped worktrees and executes only the named unittest modules on the host. `mcp_server.py` exposes these operations to Codex; `gui.py` remains an operations panel. Worker context is capped and secret-looking content is rejected. Usage fields remain unknown when the provider does not report them.

## Acceptance
Unit tests cover routing defaults, model parsing, workspace validation, dependency cycles, validation-module safety, and unknown usage. On a disposable test repository, run three simultaneous real OpenCode workers and compare against Codex only when both paths can be measured. If the sandbox blocks a valid paired run, report that fact without simulating a savings result.
