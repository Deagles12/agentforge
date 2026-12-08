# Changelog

## AgentForge 2.0 - stage A

- Breaking: external-model delegation needs explicit per-project consent (`project-consent <repo> allow`); the implicit default-on was removed. One policy (`agentforge/policy.py`) covers the native gateway, standalone MCP server and CLI, and is re-checked before every worker attempt.
- Automatic worker recovery: retries, model switching, per-model cooldowns and circuit breaker, `retry_wait` and `recovery_exhausted` statuses with an explicit handoff to the coordinator.
- MCP: `agentforge_status` recovery view, `recovery_active`, `coordinator_may_take`; new `agentforge_wait` and `agentforge_cancel_task`; `idempotency_key` on `agentforge_enqueue`; paged `agentforge_result` that includes untracked files; `agentforge_recommend` uses per-model cooldowns instead of a one-hour global block.
- Skills and coordinator guide describe worker-first recovery. Git worktrees are still not a security sandbox.

- Review fixes: orphaned running tasks are resumed on start; failures classify only provider error/retry events; consent enforced in `runtime.service()` and read from the dashboard's settings file; `task_kind` on enqueue; `agentforge_result` diffs on a throwaway index; setup probes retry transient errors; atomic settings save; idempotency keys do not return dead tasks.

## Unreleased

- Added an authenticated loopback gateway for native Codex and Claude Code MCP clients, project-scoped session binding and worker result retrieval.
- Made the standalone prompt form optional and added a native-session monitor.

- Added separate Claude account and API model selectors, custom aliases, and model-specific effort hints.
- Persisted live usage samples for coordinators and workers, with SSE refresh and filters by provider, model and agent.

- Added coordinator adapters, model and effort settings, per-session Anthropic API consent, and separate Codex and Claude Code usage metrics.
- Added a compact agent inspector and handled HTTP client disconnects on Windows without duplicate responses.

- Added Claude Code as a selectable coordinator with per-session MCP, separate console events, and reported usage in session history.

- Replaced the web dashboard with a full-width Swarm Control Center, task inspector, unified live console, session history, usage and settings.
- Added durable run identity and event history, paginated REST reads and resumable server-sent events.
- Added task retry lineage, queue controls, review and integration tracking, process-tree ownership and interrupted-session recovery.
- Added free-model selection, actual connection and authentication probes, and provider telemetry that preserves unknown values.
- Preserved the loopback server, origin checks, fixed workspace, Credential Manager and isolated local Git worktrees.
