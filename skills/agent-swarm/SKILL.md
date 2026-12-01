---
name: agent-swarm
description: Route bounded coding work to measured, low-cost OpenCode workers while keeping architecture, risk, and integration in Codex.
---

# AgentForge task routing

Use the AgentForge MCP tools when they are available. Codex remains responsible for task decomposition, design decisions, integration, and final review.

## Decide whether a worker is worthwhile

1. Use ordinary commands for deterministic work such as running existing tests, formatting, linting, searching, and listing files. Do not spend a model call on these jobs.
2. Keep architecture, security, authentication, migrations, deployment, permission changes, and tightly coupled edits in Codex.
3. Split only independent, low or medium risk tasks with a clear acceptance check. Call `agentforge_recommend` before enqueueing.
4. `trial` means use only for a disposable, non-private benchmark until Codex has recorded enough accepted reviews. Never treat an unreviewed completion as evidence of quality.
5. If the task is coupled, unclear, or likely to require substantial integration, keep it in Codex.

## Keep worker context small

- Send one bounded task, no conversation transcript.
- Include only the relevant file paths and a short factual context summary (up to a few paragraphs).
- State an observable acceptance check and pass the relevant unittest module names in `tests`. AgentForge runs those checks locally after the worker exits; don't spend model context running tests or summarizing their output.
- Never include secrets, credentials, `.env`, unrelated source, or private context with an unapproved provider.
- Do not give workers another agent's full output; summarize only the dependency facts they need.

## Run and review

- Use `agentforge_enqueue` with a concise title, prompt, relevant `files`, short `context`, and only the needed `tests` modules.
- Use `agentforge_start` to run the bounded queue. Do not enable paid models unless the user has explicitly enabled and approved them.
- Review the diff in the task's local worktree. Run relevant validation and integrate changes yourself.
- Call `agentforge_review` with the observed accepted/rework outcome after review. This is the source of model quality history.
- Do not push worker branches. Do not claim savings from model price alone; use paired benchmark evidence with actual token data and equal quality checks.
