# Changelog

## AgentForge 2.0 - stage A

- Breaking: external-model delegation needs explicit per-project consent (`project-consent <repo> allow`); the implicit default-on was removed. One policy (`agentforge/policy.py`) covers the native gateway, standalone MCP server and CLI, and is re-checked before every worker attempt.
- Automatic worker recovery: retries, model switching, per-model cooldowns and circuit breaker, `retry_wait` and `recovery_exhausted` statuses with an explicit handoff to the coordinator.
- MCP: `agentforge_status` recovery view, `recovery_active`, `coordinator_may_take`; new `agentforge_wait` and `agentforge_cancel_task`; `idempotency_key` on `agentforge_enqueue`; paged `agentforge_result` that includes untracked files; `agentforge_recommend` uses per-model cooldowns instead of a one-hour global block.
- Skills and coordinator guide describe worker-first recovery. Git worktrees are still not a security sandbox.

- Review fixes: orphaned running tasks are resumed on start; failures classify only provider error/retry events; consent enforced in `runtime.service()` and read from the dashboard's settings file; `task_kind` on enqueue; `agentforge_result` diffs on a throwaway index; setup probes retry transient errors; atomic settings save; idempotency keys do not return dead tasks.

## AgentForge 2.0 - stage B (store/scheduler)

- Retry keeps the logical task id: the failed row is re-queued, attempt history is kept, numbering stays monotonic and the policy budget restarts; blocked dependents return to `queued`.
- A dependency on a `code_change` task is ready only after integration (`dependency_ready` setting: `integrated` default, or `completed`); successors branch from the newest `integrated_commit` of their dependencies when reachable, else HEAD. Cross-session dependencies are rejected.
- Per-run controls for a shared scheduler: `cancel_run`, per-run pause, round-robin claiming across runs; event-driven wakeup instead of 200 ms polling.
- Validation: states `not_requested|passed|failed|timed_out|skipped`; allow-listed adapters `pytest:<path>` and `npm:<script>` next to unittest modules; missing runner -> `skipped`.
- `code_change` results store `acceptance_json` (changed, untracked, `scope_violations`); scope violations warn but do not fail.

## AgentForge 2.0 - stages C-E

- C: fair model ranking (Wilson/Beta, bounded penalties), TTL caches for catalog and `run --help`, `WorkerAdapter` (opencode default; experimental `openrouter-direct` and `openai-compatible`; settings `worker_harnesses`, `openai_base_url`, `worker_limits`), `ContextBuilder`.
- D: dashboard `/api/projects` and `project=` parameter, recovery states, same-id retry and cancel, SSE cursor resume, retention prune, settings passthrough.
- B: verified integration and startup recovery of registered projects (never launches workers).
- E: benchmark runner and `scripts/smoke_live.py`; numbers in `docs/benchmark-status.md`.
- Fix: worktree setup no longer re-resolves the not-yet-created path; containment is a lexical check against the workspace resolved once, and setup is retried once before `config_fatal`.

## AgentForge 2.0 - hardening (AF-02 partial)

- Worker isolation checks (`isolation.py`): links/junctions refused, git run without hooks and user config, env allowlist, scratch HOME for direct workers. `worker_isolation` `best_effort|strict`; `strict` refuses OpenCode workers and test execution. Not an OS sandbox.
- `settings.json` `schema_version` 2 with migration; unknown keys are reported; new keys `worker_isolation`, `worktree_retention_days`.
- Orphan worktree/branch cleanup: `AgentForge.cleanup_worktrees(dry_run=True)`.
- Recovery skips projects whose scheduler lock is held; ranking segmented by task kind and stack; `credentials.redact` also masks Bearer, password, GitHub tokens and PEM blocks.
- Dashboard: attempt/model filters, Agents filters, mode selector in the top panel, `worker_isolation` in Settings. W19/W20 have automated server-side tests.

## AgentForge 2.0 - follow-up

- Cooldowns persist: `CooldownRegistry.persistent` writes `cooldowns.json` beside the project registry; entries that expired while the service was down load half-open.
- `worker_limits` accepts `memory_mb`, `job_memory_mb`, `cpu_percent` (Windows Job Objects); each attempt's log reports applied limits and those "not in force". Non-Windows: unsupported.
- `agentforge/resources.py`: ctypes RAM/CPU sampling without psutil. Benchmark rows gain `service_peak_rss_mb`, `service_cpu_s`, `children_peak_rss_mb`, `children_cpu_s` (null when unknown; children values are polled lower bounds).
- Adapter `events()` and `normalize_error` are used by the supervise/failure path. `add_dependency` rejects cross-run dependencies. `route_evidence` makes `recommend_route` use segment evidence.
- Cross-process wake file (`<db dir>/wake`, about 0.1 s) replaces up-to-1 s enqueue latency for `add_task`.
- Dashboard: token required on `/api` GET routes (SSE uses a derived ticket); OpenRouter coordinator chat can be launched from the UI on Windows after consent/key/model checks; compact Overview.
- CLI: `cleanup-worktrees <repo> [--apply]`.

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
