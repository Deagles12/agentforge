---
name: agentforge-native
description: Use AgentForge for eligible independent software implementation work in a Git project while keeping the result in the current Codex or Claude Code chat.
---

For software implementation, bind to the Git root of the current project with agentforge_set_project. Ask agentforge_recommend before deciding whether to delegate a bounded independent task. Use ordinary local commands for deterministic work and keep coupled, high-risk, and architectural changes in the current chat.

Continue directly when AgentForge is offline or recommends direct work. Delegate only when it recommends worker and the source is approved for the provider. Trial routes are disposable benchmark work only. Do not send chat transcripts, secrets, or files from outside the selected Git project.

For delegated work, enqueue narrow tasks with minimal file lists, start the queue, then check status. Retrieve the result with agentforge_result, verify and integrate accepted changes, and record actual review and integration. Report the result in the current chat.

When resuming in a new chat, bind the same Git root and call `agentforge_review_queue` to find results awaiting review from closed native sessions. If you already know the task ID, use `agentforge_result` directly. Inspect the worktree and record the actual outcome with `agentforge_review`. Record integration only after applying the accepted changes. In the current session, wait for the worker and validation to finish before recording review.

In Swarm mode, check for independent bounded subtasks early and use agentforge_recommend before delegating. Keep quality-gated trial work disposable. In Auto mode, recommend based on the task. In Direct mode, leave the worker queue idle. If your client exits while the queue is running, the background service can finish approved tasks and expose their results through agentforge_review_queue after the run closes.
