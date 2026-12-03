---
name: agentforge-native
description: Use AgentForge for eligible independent software implementation work in a Git project while keeping the result in the current Codex or Claude Code chat. Also says which local subagent to use when free workers are unavailable or rate-limited.
---

The main session (Opus in Claude Code) stays the coordinator for every task: it plans, splits work, reviews every result and integrates it. Workers and subagents only implement.

For software implementation, bind to the Git root of the current project with agentforge_set_project. Ask agentforge_recommend before deciding whether to delegate a bounded independent task. Use ordinary local commands for deterministic work and keep coupled, high-risk, and architectural changes in the current chat. The AgentForge service starts by itself on the first call and stops after 30 idle minutes.

Delegate only when it recommends worker or trial and the source is approved for the provider. Do not send chat transcripts, secrets, or files from outside the selected Git project. Commit the files a worker needs first: workers start from HEAD.

For delegated work, enqueue narrow tasks with minimal file lists and `tests` as Python unittest module names (or none), start the queue, then check status until the task leaves starting/running/testing. Retrieve the result with agentforge_result, verify it, apply accepted changes to the main tree yourself (for example `git -C <worktree> diff <base_commit> -- <files> | git apply`), run the project's checks, and record review (agentforge_review) and integration (agentforge_integrated) before ending the session.

Fall back to local subagents, keeping the same coordinator role, when any of these is true: AgentForge is offline, agentforge_recommend returns `limited: true` or a non-worker route for a task you meant to delegate, or a worker task fails on a rate limit (429, `provider.rate_limit`, `free-models-per-day`). In Claude Code:
- Code changes: the `coder` agent (Sonnet).
- Search, docs, rereading long logs, threads or files to warm up context: the `researcher` agent or `Explore` with `model: haiku`.
- Small edits stay in the main session.
Report in the chat which route each piece took.

When resuming in a new chat, bind the same Git root and call `agentforge_review_queue` to find results awaiting review from closed native sessions. If you already know the task ID, use `agentforge_result` directly. Inspect the worktree and record the actual outcome with `agentforge_review`. Record integration only after applying the accepted changes. In the current session, wait for the worker and validation to finish before recording review.

In Swarm mode, check for independent bounded subtasks early and use agentforge_recommend before delegating. Trial work is fine for bounded tasks you review yourself. In Auto mode, recommend based on the task. In Direct mode, leave the worker queue idle. If your client exits while the queue is running, the background service can finish approved tasks and expose their results through agentforge_review_queue after the run closes.
