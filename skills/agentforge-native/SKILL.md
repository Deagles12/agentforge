---
name: agentforge-native
description: Use AgentForge for eligible independent software implementation work in a Git project while keeping the result in the current Codex or Claude Code chat. Also says which local subagent to use when free workers are unavailable or rate-limited.
---

The main session (Opus in Claude Code) stays the coordinator for every task: it plans, splits work, reviews every result and integrates it. Workers and subagents only implement.

For software implementation, bind to the Git root of the current project with agentforge_set_project. Ask agentforge_recommend before deciding whether to delegate a bounded independent task. Use ordinary local commands for deterministic work and keep coupled, high-risk, and architectural changes in the current chat. The AgentForge service starts by itself on the first call and stops after 30 idle minutes.

Delegate only when it recommends worker or trial and the source is approved for the provider. Do not send chat transcripts, secrets, or files from outside the selected Git project. Commit the files a worker needs first: workers start from HEAD.

For delegated work, enqueue narrow tasks with minimal file lists and `tests` as Python unittest module names (or none), start the queue, then follow it with `agentforge_wait` until the task leaves queued/starting/running/testing/retry_wait. Retrieve the result with agentforge_result, verify it, apply accepted changes to the main tree yourself (for example `git -C <worktree> diff <base_commit> -- <files> | git apply`), run the project's checks, and record review (agentforge_review) and integration (agentforge_integrated) before ending the session.

Worker-first recovery: retries, model switches and cooldowns are automatic. Never re-enqueue a task that is still in recovery, and never run a local copy of a task whose status is queued, starting, running, testing or retry_wait. To wait, call `agentforge_wait` (bounded to 25 s per call) in slices while you do independent work; `agentforge_status` shows each task's `recovery` view, `recovery_active` and `coordinator_may_take`. Take a task over locally only when its status is `recovery_exhausted` with `fallback_allowed: true` (read `fallback_reason`), when delegation is denied (Direct mode or no project consent: use the denial reason; consent is enabled once with `python -m agentforge.cli project-consent <repo> allow`), or on fatal categories (`auth`, `config_fatal`): tell the user and do not loop. Cancel with `agentforge_cancel_task`. Partial diffs of failed attempts stay in the retained worktrees listed in `recovery.attempts` of `agentforge_result` (page long diffs with `offset`/`limit`). Pass an `idempotency_key` to `agentforge_enqueue` so a retried request returns the same task.

Fall back to local subagents, keeping the same coordinator role, when any of these is true: AgentForge is offline, agentforge_recommend returns `limited: true` (every free model is cooling down) or a non-worker route for a task you meant to delegate, or a worker task ends in `recovery_exhausted` with `fallback_allowed: true` (rate limits such as 429 or `free-models-per-day` are retried and switched automatically first). In Claude Code:
- Code changes: the `coder` agent (Sonnet).
- Search, docs, rereading long logs, threads or files to warm up context: the `researcher` agent or `Explore` with `model: haiku`.
- Small edits stay in the main session.
Report in the chat which route each piece took.

When resuming in a new chat, bind the same Git root and call `agentforge_review_queue` to find results awaiting review from closed native sessions. If you already know the task ID, use `agentforge_result` directly. Inspect the worktree and record the actual outcome with `agentforge_review`. Record integration only after applying the accepted changes. In the current session, wait for the worker and validation to finish before recording review.

In Swarm mode, check for independent bounded subtasks early and use agentforge_recommend before delegating. Trial work is fine for bounded tasks you review yourself. In Auto mode, recommend based on the task. In Direct mode, leave the worker queue idle. If your client exits while the queue is running, the background service can finish approved tasks and expose their results through agentforge_review_queue after the run closes.

Sessions of one project share the project's workers and the global worker limit, and each session has its own run. `agentforge_pause` and `agentforge_stop` affect only your session's tasks (pause holds your queued tasks, stop cancels them); never expect them to touch another chat. A task with `depends_on` starts only after its predecessor is integrated, so call `agentforge_integrated` for it. `agentforge_integrated` is verified against the working tree: every file in `agentforge_result.acceptance` (changed or untracked) must match the worktree copy (line endings ignored), otherwise it fails with the paths that are not applied yet.
