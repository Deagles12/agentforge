# AgentForge 2.0

- [x] Foundation. Preserve existing SQLite data, add run identity and durable event cursors, keep legacy REST callers working.
- [x] Dashboard shell. Full-width layout, navigation, swarm view, paged tasks and inspector.
- [x] Runtime. Replayable SSE, consolidated console, history, diagnostics and lifecycle controls.
- [x] Analytics. Separate Codex and worker telemetry, model quality and per-session totals.
- [x] Stage A. Recovery, watchdog, task ownership, per-project consent.
- [x] Stage B. Shared project scheduler, same-id retry, integrated-dependency readiness, validation adapters, acceptance/scope, verified integration, startup recovery.
- [x] Stage C. Fair ranking, caches, WorkerAdapter (opencode default; direct adapters experimental), ContextBuilder.
- [x] Stage D. Dashboard projects, recovery states, retry/cancel, SSE resume, retention, settings.
- [x] Stage E. Benchmark and smoke tooling (see `docs/benchmark-status.md`).
- [x] AF-02 partial. Verified path/git/env checks, `worker_isolation` best_effort|strict, orphan worktree cleanup (API only).
- [ ] AF-02 remainder. OS-level sandbox for workers and test execution.
- [x] Persistent cooldown registry, Job Object limits, ctypes RAM/CPU sampling, cross-process wake, dashboard GET token, in-UI OpenRouter chat launch, worktree cleanup CLI.
- [ ] Exercise Job Object limit enforcement under a real worker load (only a unit test so far); non-Windows limits.
- [ ] Automated browser test for the dashboard (W19 browser check is manual; server-side tests are automated); remaining spec items.
- [ ] Provider acceptance. Larger live runs on free models (smoke was n=1 and rate limited); coordinator baseline measurement; larger RAM/CPU samples.
