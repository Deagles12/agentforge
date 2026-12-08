# NOTES: AgentForge

Terse decision log. Source of truth for what's decided. Read this before searching chats.
Format: `D## [tag] decision` (one line). Superseded: strike it through and point to the new ID.
Tags: tech, sec, tool, open.

## Index
- Tech: D01, D02, D03, D04, D05, D08, D09, D10, D11, D12, D13
- Security: D06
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

## Open questions
- D07 [open] AF-02 real filesystem isolation for workers and test execution; cooldown registry is in-memory only (lost on restart).
