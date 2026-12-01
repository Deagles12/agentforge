# AgentForge MVP Implementation Plan

> **For agentic workers:** use this plan task-by-task; no subagents are used in this implementation.

**Goal:** Build a local Windows AgentForge controller that routes safe, free-first tasks to isolated OpenCode workers and integrates with Codex through MCP.

**Architecture:** Python stdlib provides SQLite state, CLI discovery, scheduling, a stdio MCP endpoint, and a Tkinter control panel. Each worker uses a Git worktree nested under the selected repository; worker invocations cannot recurse through AgentForge MCP.

**Tech Stack:** Python 3.10+, SQLite, Tkinter, Git, OpenCode CLI, Codex CLI.

**Spec:** `docs/superpowers/specs/2026-12-01-agentforge-design.md`

## Global Constraints
- Windows local app; no push; no changes outside selected project workspace.
- Paid API routing is disabled by default; no secrets printed or copied.
- Up to five workers; worker count configurable from 1 to 5.
- Usage and costs derive only from provider-reported events; unavailable values stay unknown.
- No extra Python runtime dependencies.

## Review Focus
- Invalid or non-Git workspace: rejected before any worktree creation.
- Dependency cycles: rejected at insertion.
- Provider auth or network failures: persisted as real errors and retried only within the configured bound.
- Missing usage metadata: shown as unknown, never estimated.
- Worker recursion and path escape: blocked before CLI invocation.

---

### Task 1: Core settings, provider discovery, and database

**Files:** `agentforge/config.py`, `agentforge/providers.py`, `agentforge/db.py`, `tests/test_core.py`

- [x] Write tests for free-first routing, workspace checks, model parsing, dependency cycles, and unknown usage.
- [x] Run tests and observe missing implementation failure.
- [x] Implement settings, discovery, safe workspace validation, and SQLite task/usage/review state.
- [ ] Run the final consolidated suite `python -m unittest discover -v`.

### Task 2: Worker scheduler and safety boundary

**Files:** `agentforge/orchestrator.py`, `agentforge/db.py`, `tests/test_orchestrator.py`

- [x] Test worker limit bounds and dependency-ready selection.
- [x] Implement bounded scheduling, isolated Git worktrees, no-push execution, logs, retries, and provider event accounting.
- [x] Run requested unittest modules on the host after the worker exits.
- [x] Run three real concurrent workers in an isolated synthetic repository; each scoped test passed.

### Task 3: Codex MCP, CLI, and GUI

**Files:** `agentforge/mcp_server.py`, `agentforge/cli.py`, `agentforge/gui.py`, `pyproject.toml`, `README.md`

- [x] Implement stdio MCP tools and local CLI controls.
- [x] Implement the monochrome Tkinter queue/agent/log/usage/settings panel.
- [x] Install the global skill and register MCP through `codex mcp add` without replacing other entries.
- [ ] Run final compile, CLI, and unittest checks.

### Task 4: Global install and real parallel trial

**Files:** global Codex skill `skills/agent-swarm/SKILL.md`; Codex MCP registration.

- [x] Install skill and register MCP without replacing existing settings.
- [x] Create a disposable repository and start three real concurrent OpenCode workers.
- [x] Record provider-reported usage, cost, and individual test outcomes in `docs/benchmark-status.md`.
- [ ] Confirm 60–80% savings against Codex. The CLI sandbox blocked a valid paired baseline, so no savings ratio is claimed.
