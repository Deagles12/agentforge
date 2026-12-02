# AgentForge

Local Windows control plane for independent OpenCode coding workers. Codex remains the architect and reviewer; AgentForge provides task isolation, model discovery, queue controls, logs, and provider-reported usage.

## Requirements

- Windows 10/11, Python 3.10+, Git, and OpenCode CLI on `PATH`.
- OpenCode model authentication configured separately by the user. AgentForge never prints credentials. Paid models are excluded unless explicitly enabled.

## Start

```powershell
python -m agentforge.cli models
python -m agentforge.cli project D:\path\to\git-project
python -m agentforge.cli gui
```

Codex should use ordinary scripts for routine commands, keep architecture and high-risk decisions, and delegate only bounded independent changes. `agentforge_recommend` applies that policy and requires measured quality before automatic worker routing. `agentforge_enqueue` accepts a short context, scoped file list, and unittest module names; the host runs only those named tests after the worker exits, avoiding test output in model context. Use `agentforge_start` or the GUI to run queued tasks. Each task gets a local branch and worktree beneath `<project>/.agentforge/worktrees`; workers never push. Review changes there and merge or cherry-pick only after Codex review.

## MCP

Run `python -m agentforge.cli mcp` over stdio. The Codex MCP registration is installed by the setup script. The MCP server exposes model discovery, queue status, enqueue, logs, and start/pause/stop tools.

## GUI

The Tkinter panel is a small operations view. Task creation stays in Codex; the panel shows workers/tasks, status, logs, actual token/cost fields when OpenCode reports them, and queue controls/settings.

## Web dashboard

Run on the computer that holds the Git workspace:

    python -m agentforge.cli web --project D:/path/to/git-project

The browser opens at http://127.0.0.1:8765/. Omit the project flag to use the project selected in AgentForge. Use --no-open to prevent opening a browser or --port to pick another local port.

The dashboard shows live queue state, worker count, tasks, validation, logs and measured token and cost totals. Create and review tasks in Codex. Use the dashboard or the desktop GUI as the main queue controller, not both: Stop pauses scheduling across the project and terminates only workers started by that dashboard process. The dashboard binds to loopback and is not a public web service. Closing the tab does not stop the local server; press Ctrl+C in its terminal.

## Safety and data

- `allow_paid` defaults to `false`; free OpenCode models are preferred.
- A hard budget keeps paid models disabled because providers do not expose a reliable per-call cap.
- No Python packages are required at runtime.
- SQLite stores task state at `<project>/.agentforge/state.sqlite3`.
- Codex review outcomes and actual provider tokens build per-model acceptance, rework, and token-efficiency history. Automatic routing starts only after at least three reviewed low-risk tasks with 75% acceptance (five for medium-risk tasks at 85%). At most two retries are allowed per task.
- Worker process environments exclude API key/token/secret variables and ask OpenCode to load an MCP-disabled config overlay. OpenCode's own saved provider authentication remains local.
- No push command is issued. Worker branches and worktrees remain local for review.
- API request quota is displayed as “not reported” because the installed provider interface did not expose quota data during setup.
- Use only providers approved for the repository's source. A model appearing in discovery does not mean its terms or access are approved.

## Measured usage

The three-task free-model smoke test, including actual provider tokens and the blocked Codex baseline setup, is documented in [`docs/benchmark-status.md`](docs/benchmark-status.md). It does not establish a 60–80% savings claim.

## Setup

From the repo, run `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1`. It installs the global Codex `agent-swarm` skill and registers a new `agentforge` MCP server through `codex mcp add`, preserving other MCP entries. Run `python -m unittest discover -v` for local checks.
