---
name: agent-swarm
description: Use when implementing software with AgentForge MCP available and deciding whether to run a script, work in Codex, or delegate bounded work to an approved OpenCode provider.
---

# AgentForge task routing

Codex owns the design, implementation plan, integration, and final verification. Consult `agentforge_recommend` before choosing an implementation route. Pass a short description, whether the work is independent, and its risk and complexity.

| Recommendation | Action |
|---|---|
| `script` | Use ordinary commands for repeatable work such as searching, formatting, or running tests. |
| `codex` | Work in Codex. Keep architecture, security, migrations, and coupled changes here. |
| `trial` | Use only in a disposable, non-private benchmark. Record actual review results before relying on automatic routing. |
| `worker` | Delegate only an independent task with a clear acceptance check and approval to share its source with the selected provider. |

If the MCP server is unavailable, the provider is unapproved, or no eligible free worker is available, continue in Codex. Keep paid models disabled.

## Dispatch and review

1. Confirm the Git root with `agentforge_status`. Select it with `agentforge_set_project` when using a regular Codex chat. Dashboard sessions already use the dashboard workspace.
2. Use `agentforge_enqueue` with one bounded task, the smallest relevant `files` list, brief `context`, and observable acceptance criteria. Add targeted unittest modules in `tests` when available. AgentForge runs them locally. Keep secrets and unrelated source out of the request.
3. Use `agentforge_start` to start the queue. Follow progress with `agentforge_wait` (bounded long poll) and `agentforge_status`; use `agentforge_logs` for a specific task when needed.
4. Inspect the worker’s local Git diff and verify the requested behavior. Use `agentforge_review` to record whether you accepted it and whether rework was required. Integrate accepted changes yourself and record the actual integration with `agentforge_integrated`. Report what you verified and anything still pending.

## Recovery

Worker-first recovery: retries, model switches and cooldowns are automatic. Never re-enqueue a task that is still in recovery, and never run a local copy of a task whose status is queued, starting, running, testing or retry_wait. To wait, call `agentforge_wait` (bounded to 25 s per call) in slices while you do independent work; `agentforge_status` shows each task's `recovery` view, `recovery_active` and `coordinator_may_take`. Take a task over locally only when its status is `recovery_exhausted` with `fallback_allowed: true` (read `fallback_reason`), when delegation is denied (Direct mode or no project consent: use the denial reason; consent is enabled once with `python -m agentforge.cli project-consent <repo> allow`), or on fatal categories (`auth`, `config_fatal`): tell the user and do not loop. Cancel with `agentforge_cancel_task`. Partial diffs of failed attempts stay in the retained worktrees listed in `recovery.attempts` of `agentforge_result` (page long diffs with `offset`/`limit`). Pass an `idempotency_key` to `agentforge_enqueue` so a retried request returns the same task.
