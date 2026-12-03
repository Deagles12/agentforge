# Progress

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
- Locks prevent simultaneous local scheduler ownership. Windows jobs and Unix process groups own child processes, and the store reconciles interrupted sessions on startup.

## Analytics

- The usage view separates reported Codex input/cache/output from worker tokens and costs. It supports selection by session and reports observed review, failure and retry outcomes.

## QA and remaining acceptance

- 40 automated tests, including SQLite migration, cursor replay over HTTP, interrupted run recovery, 1/3/5-worker claim limits, task search and paging, real Git worktrees with a fixture subprocess, and child process termination.
- Live Codex run passed an MCP status call, workspace file write/read verification, and durable run and event persistence. Codex reported 80,910 input tokens, including 67,712 cached, and 207 output tokens. Codex cost was unavailable.
- All three requested free IDs are listed in the OpenRouter catalog. The credential store has no OpenRouter key. Actual routes, model responses, worker costs and model QA were unavailable.
- The execution policy rejected browser launch for Edge and Chrome. The local HTTP server and fixture API responded, but browser screenshots, viewport checks and visual review are pending.
