---
name: ddm-gamedev-qa
description: Independently verify game asset and code changes before integration; use evidence-based acceptance criteria and prevent false completion.
---

# DDM game development quality gate

The coordinator defines the brief, file scope, baseline and acceptance criteria before dispatch. Workers implement independently; the reviewer must inspect their actual changes rather than trust their summaries.

1. Record baseline commit, target engine/version, requested behavior and resource budgets.
2. Inspect diff for unrelated changes, broken paths, missing dependencies, secrets, licensing and save/network compatibility.
3. Verify geometry, transforms, UVs, material bindings, collision and LODs where relevant. Record measured counts and compare to baseline or explicit budget.
4. Run appropriate local static checks and engine build/tests. For visual tasks inspect before/after captures from matching cameras, preferably with a vision-capable reviewer. For runtime tasks exercise the actual user-facing action.
5. Return a concise result: PASS / FAIL / BLOCKED for each criterion; commands, observed outputs, changed paths, remaining risks. A missing tool, unexecuted test, inaccessible screenshot or failed build is not PASS.
6. Coordinator reviews changes and integrates only accepted work. Record actual AgentForge review and integration separately.

For independent tasks use the existing AgentForge recommendation, enqueue, start and review workflow. Use deterministic scripts for repeatable measurements. No paid calls, publishing, secret sharing or recursive workers.
