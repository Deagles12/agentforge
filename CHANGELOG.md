# Changelog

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
