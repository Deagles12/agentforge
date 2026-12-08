# Progress

## AgentForge 2.0 - stages A-E (branch `feat/af2-stage-a`)

Done, with tests:
- **A.** Per-project consent policy (`policy.py`) checked before every attempt; worker recovery (attempts, watchdog timeouts, cooldowns/circuit breaker, handoff with task ownership) in `recovery.py`; MCP recovery surface (`agentforge_wait`, `agentforge_cancel_task`, `idempotency_key`, paged `agentforge_result`).
- **B.** Shared per-project scheduler with session-scoped pause/stop and fair claiming; same-id retry; dependencies ready after integration; validation adapters; acceptance/scope; verified integration; startup recovery of registered projects (never launches workers).
- **C.** Fair ranking, catalog/capability caches, `WorkerAdapter` (opencode default; experimental `openrouter-direct`, `openai-compatible`), `ContextBuilder`.
- **D.** Dashboard: `/api/projects`, `project=` parameter, recovery states, same-id retry/cancel, SSE cursor resume, retention prune, settings passthrough.
- **E.** `agentforge/benchmark.py`, `scripts/benchmark.py`, `scripts/smoke_live.py`. Results and caveats: [docs/benchmark-status.md](docs/benchmark-status.md).
- Worktree setup uses one resolved workspace path with a lexical containment check and one retry (an intermittent "escaped selected workspace" fatal appeared once in a benchmark; not reproduced, hardened).

- **Follow-up (after the AF-02 pass).** Persistent cooldowns (`CooldownRegistry.persistent`, `cooldowns.json` beside the registry; expired entries load half-open). Job Object limits via `worker_limits` `memory_mb`/`job_memory_mb`/`cpu_percent`, with the applied vs not-in-force result logged per attempt. ctypes RAM/CPU sampling (`agentforge/resources.py`, no psutil) and benchmark columns `service_peak_rss_mb`, `service_cpu_s`, `children_peak_rss_mb`, `children_cpu_s`. Adapter `events()`/`normalize_error` wired into `_supervise`/`_failure`. `add_dependency` same-run rule. `route_evidence` for segmented `recommend_route`. Cross-process wake (`<db dir>/wake`, ~0.1 s). Dashboard token on `/api` GET plus an SSE ticket. In-UI OpenRouter chat launch (Windows; consent, key and model prechecks). Compact Overview. `cleanup-worktrees <repo> [--apply]` CLI.
- **AF-02 (partial).** `isolation.py`: verified path/git/env checks, `worker_isolation` best_effort|strict, `settings.json` `schema_version` 2 with migration. Orphan worktree cleanup (`cleanup.py`, `cleanup_worktrees(dry_run=True)`, `worktree_retention_days`). Recovery skips projects whose scheduler lock is held; ranking is segmented by kind/stack; wider secrets redaction; automated server-side tests for W19/W20; dashboard attempt/model and Agents filters, mode selector, `worker_isolation` in Settings.

Known limitations / not done:
- No OS sandbox: OpenCode keeps the real profile, and best_effort validation runs worker-supplied tests on the host. Use a separate account or VM for untrusted tasks.
- W19 browser check is manual.
- Cancel and SSE still poll SQLite; only `add_task` touches the cross-process wake file.
- Job Object limits (`memory_mb`, `job_memory_mb`, `cpu_percent`) were not exercised for enforcement beyond a unit test on this host; unsupported on non-Windows.
- Codex/Claude workers are not implemented.
- Direct OpenRouter and OpenAI-compatible adapters are experimental.
- Coordinator baseline and savings are not measured. RAM/CPU columns exist (ctypes sampling, children are polled lower bounds, null when unknown) but live samples are tiny.
- Live smoke is n=1 per cell and hits free-tier rate limits.
- Some spec items are not covered.

## Native integration

- The local service owns project-bound native worker queues. The stdio bridge forwards MCP calls without spawning a coordinator. The browser is optional.
- Loopback HTTP smoke test confirmed binding to a separate Git repository, persisted run history, missing-consent rejection and closing a native session.
- Interactive Codex Desktop and authenticated Claude Code acceptance, hooks, and complete cross-project activity history in the dashboard remain pending.

## Model selector and live usage

- The launch form was collapsed and disabled submission when prerequisites failed, so users received no click feedback. The visible form now explains the blocker, supports Ctrl+Enter and shows coordinator replies and errors under the prompt.
- A real dashboard HTTP request started Codex and reached AgentForge MCP. Codex then returned its usage-limit error before creating `test.txt`. The authenticated Claude run and browser click remain unverified.

- Account mode previously had an empty model list because discovery only used the Anthropic Models API. The dropdown now uses documented CLI aliases with unverified availability in account mode, and a paged authenticated catalog in API mode. Selections are stored separately. The form also accepts custom IDs and bracket aliases.
- Usage previously arrived in database-backed views only after the run or worker finished. Confirmed CLI measurements now update SQLite and emit SSE events before completion. Claude message fragments are merged by message ID and final totals reconcile the interim snapshot. Historical readings remain available.
- Codex reported 81,157 input tokens, including 67,712 cached, and 77 output tokens in a live check. Verified the stored snapshot, usage event and trend totals against its CLI event. Codex may only expose usage at turn completion.
- Installed official Claude Code 2.1.335 in isolated QA tools. Verified real executable detection, alias catalog and invocation with `--model sonnet`. The isolated CLI reported no login, so authenticated Sonnet/Opus runs and real Claude token streaming remain unverified. No Anthropic inference was made for QA.
- Browser QA and screenshots remain unavailable because the embedded browser service module is missing. The live SSE connection and reconnection were tested against the local HTTP server.

## Coordinator integration and dashboard refinement

- Shared runner uses separate Codex and Claude Code CLI adapters. Claude supports saved account authentication, explicit Anthropic API consent, model and effort selection, session MCP, and CLI-reported token and cost data.
- Added coordinator comparison, model and auth metadata in session history, compact system status, and an agent worktree and journal inspector.
- Verified a live Codex session with a real MCP call, workspace write and readback, and persisted session metadata. Verified both coordinator parsers, provider consent, migrations, SSE replay, and HTTP connection resets with local tests.
- Claude CLI is absent from PATH, so a live authenticated Claude run could not be verified. See the [Claude Code setup guide](https://code.claude.com/docs/en/quickstart).
- OpenCode discovered 10 free OpenRouter models. Three disposable test jobs started with `openrouter/baidu/ernie-5.5-flash-preview:free`; none returned a result within 65 seconds. AgentForge stopped them and recorded `cancelled`. Usage and cost were unavailable.
- The embedded browser runtime is missing its expected service module, so screenshots remain pending.

## Foundation

- Baseline at ee4637d plus the preceding local dashboard fixes: 31 tests passed.
- Schema changes add session and task identity without assigning old tasks to a guessed session. Existing worker logs migrate into the console timeline.

## Swarm dashboard

- Full-width layout, collapsible navigation, persistent pane sizes, active-worker view, searchable and paged tasks, and worktree inspector.
- Task completion, validation, acceptance and integration are observed separately. Git change summaries contain filenames and statuses.

## Runtime and observability

- Persisted run history, SSE cursor replay, fallback HTTP reads, console filters and export, local diagnostics and settings.
- One shared scheduler per project serves all native sessions. Windows jobs and Unix process groups own child processes, and the store reconciles interrupted sessions on startup.

## Analytics

- The usage view separates reported Codex input/cache/output from worker tokens and costs. It supports selection by session and reports observed review, failure and retry outcomes.

## QA and remaining acceptance

- 40 automated tests, including SQLite migration, cursor replay over HTTP, interrupted run recovery, 1/3/5-worker claim limits, task search and paging, real Git worktrees with a fixture subprocess, and child process termination.
- Live Codex run passed an MCP status call, workspace file write/read verification, and durable run and event persistence. Codex reported 80,910 input tokens, including 67,712 cached, and 207 output tokens. Codex cost was unavailable.
- All three requested free IDs are listed in the OpenRouter catalog. The credential store has no OpenRouter key. Actual routes, model responses, worker costs and model QA were unavailable.
- The execution policy rejected browser launch for Edge and Chrome. The local HTTP server and fixture API responded, but browser screenshots, viewport checks and visual review are pending.
