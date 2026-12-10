# NOTES: AgentForge

Terse decision log. Source of truth for what's decided. Read this before searching chats.
Format: `D## [tag] decision` (one line). Superseded: strike it through and point to the new ID.
Tags: tech, sec, tool, open.

## Index
- Tech: D01, D02, D03, D04, D05, D08, D09, D10, D11, D12, D13, D14, D15, D16, D17, D18, D19, D20, D21, D22, D23
- Security: D06, D14, D18, D22
- Open: D07

## Decisions
- D01 [tool] Claude setup from `D:/projects/_claude-template` (global rules in ~/.claude/CLAUDE.md).
- D02 [tech] AgentForge 2.0 spec lives in the owner's `AgentForge_2.0_TZ.md`; work in stages A-E on `feat/af2-stage-a` and later branches. Real local path is `D:\projects\agentforge`.
- D03 [tech] One logical task row = stable `logical_task_id`; each worker run is a row in `attempts` with its own generation token. Stale generations never overwrite newer state.
- D04 [tech] Recovery policy lives in `agentforge/recovery.py` (defaults: 4 attempts, 1 same-model retry, backoff 3/8/15s, startup 60s, idle 180s, exec 900s, budget 300s), overridable via `recovery` in settings.json.
- D05 [tech] A worker that gives up ends in `recovery_exhausted` with `owner=coordinator` (single atomic handoff). Only then may the coordinator redo the task locally. OpenCode internal 429 retries are cut at the first `retry` event so retries are not multiplied.
- D06 [sec] External-model delegation needs explicit per-project consent (`project-consent <repo> allow`) plus global consent; the old default-on is removed. Git worktrees are not a sandbox (AF-02 still open).
- D08 [tech] Retry re-queues the same task row (logical id kept); attempt numbers stay monotonic, `attempt_floor` restarts the policy budget.
- D09 [tech] A code_change dependency is ready only once the predecessor is integrated (`dependency_ready=integrated`, or `completed` in settings); successor worktree starts from the newest `integrated_commit`. Dependencies must stay within one run.
- D10 [tech] One shared scheduler per project (hub) for all native sessions; pause/stop are session-scoped; startup recovery covers all projects in `projects.json` and never launches workers.
- D11 [tech] Model ranking uses Wilson/Beta scores over all attempts plus bounded token/latency penalties (never proportional to task count); structured routing params beat the English regex fallback; catalog and `run --help` are cached with TTL and single-flight.
- D12 [tech] Worker harnesses go through `WorkerAdapter` (opencode default; `openrouter-direct` and `openai-compatible` are experimental child processes `agentforge.direct_worker` with hard scope/iteration limits). Unsupported limits are stated, never claimed.
- D13 [tech] Worktree containment check is lexical (normcase/commonpath against a workspace key set once in `__init__`) and setup is retried once before CONFIG_FATAL; the rare 'escaped workspace' fatal was not reproduced.
- D14 [sec] AF-02: worker checks are verified path/git/env checks, not an OS sandbox (`isolation.py`): links/junctions refused, git hooks/config off, env allowlist, scratch HOME for direct workers. `worker_isolation` best_effort|strict; strict refuses OpenCode workers and all validation (blocker `isolation_unavailable`). Report is only logged per attempt.
- D15 [tech] Recovery (startup and `recover_project`) try-acquires the project `scheduler.lock` and skips a project whose owner is alive; no PID from the DB is ever used to kill or mark.
- D16 [tech] Ranking is segmented by task kind and stack (stack derived from file extensions in `files_json`), shrunk to the global rate with a Beta prior (weight 4); `needs_tools`/`min_context` exclude models the catalog knows lack them, unknown capability is kept and flagged.
- D17 [tech] Orphan worktree/branch cleanup (`cleanup.py`, `AgentForge.cleanup_worktrees`, dry-run default): only terminal tasks with clean worktrees; `git worktree remove` and `branch -d`, never force. `settings.json` has `schema_version` 2 with migration; unknown keys are reported, not persisted.
- D18 [sec] `credentials.redact()` also masks `SECRET_PATTERN` (Bearer, password, gh tokens, PEM). Dashboard GET routes still rely on Host/Origin only, no token.
- D19 [tech] Cooldowns persist in `cooldowns.json` beside the registry (`CooldownRegistry.persistent`, wall-clock expiry; an expired entry loads half-open). Tests set `AGENTFORGE_REGISTRY` per test.
- D20 [tech] `worker_limits` accept `memory_mb`, `job_memory_mb`, `cpu_percent`; passed to Windows Job Object via `resources.limits_from`; the attempt log reports only what the OS accepted. RAM/CPU are sampled with ctypes (`resources.py`); `children_peak_rss_mb` is the max concurrent working set (lower bound, shared pages double-counted).
- D21 [tech] `_supervise`/`_failure` use `WorkerAdapter.events()`/`normalize_error()` (heartbeat is not progress); `add_dependency` enforces same-run; `route_evidence` uses segment counts; `Store.add_task` touches `<db dir>/wake` so enqueue from another process is seen in ~0.1 s.
- D22 [sec] Dashboard `/api` GET needs the per-process token (header; SSE uses an HMAC ticket on `/api/stream`). In-UI OpenRouter chat launch only after consent, key and model checks, no key in argv/env.
- D23 [tech] `cleanup-worktrees <repo> [--apply]` CLI (dry-run default). Live smoke n=1: 1 worker 5/5, 3 workers blocked by free-tier 429s; old RAM columns invalid (see benchmark-status).

## Open questions
- D07 [open] No OS-level sandbox (D14 only verifies paths); OpenCode keeps its real profile; coordinator baseline/savings not measured; Job Object limits never load-tested; W19 browser check is manual.
