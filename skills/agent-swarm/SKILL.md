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
3. Use `agentforge_start` to start the queue. Follow progress with `agentforge_status` and use `agentforge_logs` for a specific task when needed.
4. Inspect the worker’s local Git diff and verify the requested behavior. Use `agentforge_review` to record whether you accepted it and whether rework was required. Integrate accepted changes yourself and record the actual integration with `agentforge_integrated`. Report what you verified and anything still pending.
