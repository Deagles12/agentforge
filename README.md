# <img src="agentforge/web_assets/brand-mark.svg" width="32" height="32" alt=""> AgentForge

**License:** [MITNC-1.0](LICENSE) applies only to Deagles12’s original material in the [listed files](LICENSING.md), not to the entire repository.

**A local AI agent orchestration and monitoring platform for coding workflows.**

Use your usual Codex or Claude Code chat as the coordinator, delegate independent work to free OpenRouter models, and monitor the entire swarm from a local dashboard. AgentForge also supports an interactive OpenRouter coordinator powered by OpenCode.

AgentForge is designed to keep planning, review, and integration in the main coding session while distributing suitable implementation tasks to isolated workers. The browser dashboard is optional for everyday coding.

## Features

- Native MCP integration with Codex and Claude Code.
- Interactive OpenRouter coordinator through OpenCode, restricted to a selected free model with tool support.
- Configurable swarm of up to five parallel workers, with automatic or manual model selection, roles, and fallback models.
- Free OpenRouter worker catalog and saved swarm configurations.
- Project-scoped task queues with a shared scheduler, integration-gated dependencies, automatic worker recovery and isolated Git worktrees (not an OS sandbox, see Known limitations).
- Coordinator-controlled validation, review, and integration of worker changes.
- Local dashboard with system health, active sessions, agent inspection, task history, and live logs.
- Persistent SQLite state and live updates through Server-Sent Events (SSE).
- Optional standalone prompt execution using Codex or Claude Code.
- Pluggable worker harnesses (OpenCode by default; experimental direct OpenRouter and OpenAI-compatible adapters).
- Benchmark and smoke tooling for AgentForge's own plumbing.

## How it works

```mermaid
flowchart TD
    A[Native Codex / Claude Code / OpenCode chat] <-->|MCP| B[AgentForge local service]
    B --> C[Task scheduler and model routing]
    C --> W1[OpenRouter worker 1]
    C --> W2[OpenRouter worker 2]
    C --> W3[OpenRouter worker N]
    W1 --> R[Worker results and validation]
    W2 --> R
    W3 --> R
    R --> B
    B --> D[Dashboard and SQLite history]
    A --> E[Review and integrate accepted changes]
```

The coordinator remains the model in your current chat. It decides which work is appropriate for delegation, inspects the worker results, integrates accepted changes, and replies in the original conversation. AgentForge does not launch another coordinator on top of an attached native session.

Routine commands can run locally, while tightly coupled or high-risk changes stay with the coordinator. Delegation is guided by task characteristics, model availability, and review history.

## Requirements

- Windows and PowerShell (the primary supported setup).
- Python 3.10 or newer.
- Git.
- [OpenCode CLI](https://opencode.ai/) for workers and the optional OpenRouter coordinator.
- [Codex CLI](https://developers.openai.com/codex/) or [Claude Code CLI](https://code.claude.com/docs/en/quickstart) for the corresponding coordinator.
- An [OpenRouter API key](https://openrouter.ai/keys) for OpenRouter inference.

Ensure the required executables are available in `PATH`. The Python application does not require additional third-party Python packages.

## Quick start

### 1. Download and launch

```powershell
git clone https://github.com/Deagles12/agentforge.git
cd agentforge
.\Start-AgentForge.cmd
```

Open the dashboard at **[http://127.0.0.1:8766](http://127.0.0.1:8766/)**.

### 2. Configure your swarm

1. Open **Settings** and save your OpenRouter API key. On Windows, the key is stored in Credential Manager.
2. On **Overview**, select a coordinator and model in the task composer. Open the worker summary to edit slots and profiles.
3. Choose one to five worker slots, then select a free model for each slot or use automatic routing.
4. Select the orchestration mode and save your defaults. Use **Execution** to browse tasks and logs side by side, and open session history from its header.

Use the saved worker consent setting only for source code you are authorized to share with OpenRouter. Native sessions also require project-specific consent.

### 3. Choose your preferred coding client

| Coordinator | How to use it | Authentication |
| --- | --- | --- |
| Codex | Native chat or standalone dashboard session | Existing Codex account |
| Claude Code | Native chat or standalone dashboard session | Existing Claude account or explicitly approved Anthropic API |
| OpenRouter | Interactive OpenCode session launched by AgentForge | OpenRouter API key |

## Native chat integration (recommended)

Keep using the coding client you already know. You do not need to copy prompts into the AgentForge dashboard.

From the AgentForge repository, register the client integration:

```powershell
.\scripts\install-native.ps1 -Client codex
.\scripts\install-native.ps1 -Client claude
```

Install only the clients you want to use. Sign in with `codex login` or `claude auth login` as appropriate.

Allow delegation for a trusted Git project (required once per project, see [Project consent](#project-consent-breaking-change)):

```powershell
python -m agentforge.cli project-consent D:\git\my-project allow
```

Start the local service if it is not running:

```powershell
.\Start-AgentForge.cmd --no-open
```

Open a new Codex or Claude Code session in your project and enter your normal coding request. The installed `agentforge-native` skill guides the client to bind the current Git project, request a routing recommendation, and delegate eligible tasks through MCP.

Skill activation depends on the client. If it is not activated automatically, invoke the `agentforge-native` skill in the current client. The dashboard remains optional and can be opened while a session is running.

### OpenRouter as the coordinator

Select **OpenRouter** in the dashboard's swarm configuration, choose a free model with tool support, and apply the configuration. With the local service running, launch an interactive OpenCode chat:

```powershell
python -m agentforge.cli openrouter-chat --project D:\git\my-project
```

You can also supply an explicit model ID:

```powershell
python -m agentforge.cli openrouter-chat openrouter/<model-id>:free --project D:\git\my-project
```

Replace the placeholder with a currently available free model ID. AgentForge checks the catalog and requires OpenCode to expose only the selected model before launching. The installed OpenCode version must support the required model whitelist and `--pure` mode.

OpenRouter can be used for both the coordinator and workers without a Codex or Claude subscription, subject to free model availability, quotas, tool support, and successful routing.

### Integration management

```powershell
.\scripts\install-native.ps1 -Client codex -Action status
.\scripts\install-native.ps1 -Client claude -Action status
.\scripts\install-native.ps1 -Client claude -Action disconnect
```

To revoke project-specific delegation permission:

```powershell
python -m agentforge.cli project-consent D:\git\my-project revoke
```

See the [native integration guide](docs/native-integration.md) and [native orchestration skill](skills/agentforge-native/SKILL.md) for more details.

## Orchestration modes

| Mode | Behavior |
| --- | --- |
| **Auto** | Recommend delegation when independent tasks and worker quality justify it. |
| **Swarm** | Prioritize suitable independent worker tasks while preserving review and routing safeguards. |
| **Direct** | Keep the work in the coordinator without delegating to AgentForge workers. |

Worker slots define the maximum configured capacity, not a guarantee that every request will use every worker. New configurations apply to new sessions; they do not replace the active model in an existing native chat.

## Dashboard

| Section | Purpose |
| --- | --- |
| **Overview** | Swarm configuration, health checks, active sessions, live metrics, and recent activity. |
| **Agents** | Inspect worker models, worktrees, task results, validation, and logs. |
| **Tasks** | Browse, filter, review, and retry delegated work. |
| **Console** | Inspect live events from coordinators, MCP, workers, and validation. |
| **Usage** | Review provider-reported tokens, costs, and model performance. |
| **History** | Inspect previous runs, prompts, results, and session metadata. |
| **Settings** | Manage credentials, permissions, routing, and diagnostics. |

Closing the browser does not terminate the running local service. Pausing the queue prevents new work from being dispatched without immediately interrupting active workers.

### Standalone mode

Use the optional **New task** form for a dashboard-managed Codex or Claude Code session. The default standalone workspace is `workspace/` next to the application, initialized as a separate Git repository.

For a simple smoke test, submit: `Create hello.txt containing AgentForge works and verify its contents.`

For normal work on existing repositories, use native integration instead of copying your project into the standalone workspace.

## Project consent (breaking change)

Sending a project's code to external models needs **explicit per-project consent**. There is no default-on:

```powershell
python -m agentforge.cli project-consent D:\git\my-project allow   # one time per repository
python -m agentforge.cli project-consent D:\git\my-project revoke
```

- Delegation is allowed only when the global setting `openrouter_consent` is on, the mode is not Direct, and `<project>/.agentforge/settings.json` contains `"openrouter_consent": true`. A missing file or key means denied.
- One policy (`agentforge/policy.py`) is used by the native gateway, the standalone MCP server and `agentforge.cli enqueue`. The scheduler re-checks it before every attempt, so revoking consent stops new calls and retries immediately.
- AgentForge does not sandbox workers; it verifies worktrees contain no outbound links and runs git without hooks and user config. A worker process can still read and write anything your user account can, and validation runs worker-supplied tests on the host. Only delegate projects you are willing to expose to the worker model. See Known limitations.

## Worker recovery

Failed worker attempts are retried and switched to other free models automatically; state is stored in SQLite (`attempts` rows, task `status`, `owner`). The policy comes from `RecoveryPolicy` in `agentforge/recovery.py`. Override it with a `recovery` object in `settings.json`; `max_attempts` (not the legacy `retries` setting) bounds attempts.

| Key | Default | Meaning |
|---|---|---|
| `max_attempts` | 4 | Attempts per task across all models |
| `same_model_retries` | 1 | Extra tries on the same model before switching |
| `backoff` | 3, 8, 15 s | Delay before the next attempt (last value repeats) |
| `jitter` | 0.2 | Random spread of the delay, 0..1 |
| `startup_timeout` | 60 s | No first worker event |
| `idle_timeout` | 180 s | No output while running |
| `exec_timeout` | 900 s | Total time of one attempt |
| `recovery_budget` | 300 s | Time since the first failure before giving up |
| `cooldown_seconds` | 600 s | Model cooldown after a rate limit without `retry-after` |

Other worker-related settings keys (validated on save):

| Key | Meaning |
|---|---|
| `worker_harnesses` | Per worker slot harness name: `opencode` (default, also for empty), `openrouter-direct` or `openai-compatible` (both experimental). |
| `openai_base_url` | Base URL for `openai-compatible`; empty means the adapter's own default. |
| `worker_limits` | Limits for direct harnesses: `max_iterations` 12, `max_tool_calls` 30, `max_context_tokens` 24000, `max_output_tokens` 4000, `wall_seconds` (none). Optional OS limits for every worker process tree: `memory_mb` (per process), `job_memory_mb` (whole tree), `cpu_percent` (1-100). Values must be positive; unknown keys are rejected. OS limits are Windows Job Objects; each attempt's log says which limits were applied and which are "not in force" (e.g. `unsupported` on non-Windows). |
| `dependency_ready` | `integrated` (default) or `completed`: when a `code_change` dependency counts as ready. |
| `worker_isolation` | `best_effort` (default) or `strict`. `strict` refuses OpenCode workers and all test execution (blocker `isolation_unavailable`). Not an OS sandbox. |
| `worktree_retention_days` | 14: age after which a failed, unreviewed task's clean worktree may be cleaned up. |
| `schema_version` | 2. Older files are migrated on load (v1 only adds optional fields); a newer version is refused. Unknown keys are reported, not persisted. |

Task statuses: `queued`, `starting`, `running`, `testing`, `retry_wait` (next attempt scheduled, see `next_retry_at`), `completed`, `validation_failed`, `recovery_exhausted`, `failed`, `cancelled`, `blocked`.

- **Cooldowns and circuit breaker.** A rate-limited or unavailable model is skipped (`model:<id>` circuit open) until its cooldown ends; then one probe attempt is allowed (half-open). Cooldowns persist in `cooldowns.json` beside the project registry, so a service restart keeps them; an entry that already expired loads as half-open. A global quota error opens `account:openrouter`. `agentforge_recommend` reports `limited: true` only when every discovered free model is cooling down.
- **Handoff to the coordinator.** When recovery gives up the task becomes `recovery_exhausted` with `owner: coordinator`, `fallback_allowed: true` and a `fallback_reason`. Only then should the coordinator redo it locally. Auth and fatal configuration errors are not retried; tell the user. Partial worktrees of failed attempts are kept and listed in the `recovery.attempts` of `agentforge_result`. Worktree setup is retried once before a `config_fatal` handoff.
- **Retry keeps the task id.** A manual retry re-queues the same task row; attempt history is kept, numbering stays monotonic and the attempt budget restarts.
- **MCP surface.** `agentforge_status` adds a `recovery` view per task, `recovery_active` and `coordinator_may_take`. `agentforge_wait` is a bounded long poll (max 25 s), `agentforge_cancel_task` cancels a task, `agentforge_enqueue` accepts `idempotency_key` so a repeated request returns the same task, and `agentforge_result` pages the diff with `offset`/`limit` and includes new untracked files.

## AgentForge 2.0 overview (stages A-E)

- **A. Recovery and consent:** watchdog timeouts, attempts, cooldowns/circuit breaker, coordinator handoff, task ownership, explicit per-project consent.
- **B. Scheduler:** one shared scheduler per project for all native sessions (session-scoped pause/stop, round-robin claiming), same-id retry, dependencies ready only after integration, validation adapters (unittest modules, `pytest:<path>`, `npm:<script>`; a missing runner is `skipped`), acceptance/scope checks (scope violations warn), verified integration, and startup recovery of every project in the registry (it never launches workers; a project whose scheduler lock is held by a live owner is skipped).
- **C. Routing and harnesses:** fair model ranking over all attempts (Wilson/Beta scores, bounded token/latency penalties), segmented by task kind and stack with a shrink to the global rate; `needs_tools`/`min_context` exclude models known to lack them, TTL caches for the model catalog and capability probes, `WorkerAdapter` harnesses (OpenCode default; experimental `openrouter-direct` and `openai-compatible` child processes with hard scope/iteration limits; unsupported limits are stated, not claimed), and a `ContextBuilder` that builds the worker prompt.
- **D. Dashboard:** `/api/projects` and a `project=` parameter on reads and actions, recovery states in the task views, same-id retry and cancel, SSE with `Last-Event-ID`/`after` cursor resume, hourly retention prune (events, logs and usage samples by count and age; unfinished or unreviewed tasks are kept), settings passthrough for the keys above. The top panel has a mode selector; Agents has attempt/model filters; Settings shows `worker_isolation`.
- **E. Benchmarks:** `agentforge/benchmark.py`, `scripts/benchmark.py`, `scripts/smoke_live.py`. Numbers and caveats are only in [benchmark status](docs/benchmark-status.md); this README makes no savings claim.

- **Runtime additions.** Cross-process wake: `add_task` touches `<db dir>/wake` and an idle scheduler in another process notices within about 0.1 s. The supervise loop passes worker output through the adapter's `events()` and failures through `normalize_error`. `add_dependency` refuses dependencies across runs. `route_evidence` feeds `recommend_route` the segment's own acceptance counts when the segment has enough samples, else the global ones.
- **Resource sampling.** `agentforge/resources.py` reads RAM/CPU with ctypes (no `psutil`), Windows only. Benchmark rows carry `service_peak_rss_mb`, `service_cpu_s`, `children_peak_rss_mb`, `children_cpu_s`; unknown is `null`, never 0. Children values come from polling the process tree, so they are lower bounds (short-lived children can be missed). `children_peak_rss_mb` is the peak concurrent sum of live descendants' working sets (shared pages counted per process).
- **Dashboard token.** `/api/` GET routes need the per-process dashboard token in `X-AgentForge-Token`; `/api/stream` (EventSource cannot set headers) also accepts a derived stream ticket that is useless on other routes. Host/Origin checks still apply. The token is injected into the served page.
- **OpenRouter chat launch.** The dashboard can open the OpenCode coordinator chat (`openrouter-chat`) in its own console on Windows. It first checks project and global consent, a selected free model and a saved OpenRouter key; the key is read by the chat process from the credential store, never passed on argv. One chat per project. Overview was made more compact.

## Worktree cleanup

`python -m agentforge.cli cleanup-worktrees <repo> [--apply]` (backed by `AgentForge.cleanup_worktrees`, `agentforge/cleanup.py`) reports, and with `--apply` removes, orphan worktrees and `agentforge/*` branches. Without `--apply` it is a dry run. Safety rules: only terminal tasks; completed tasks only once integrated; failed tasks only when reviewed or older than `worktree_retention_days`; cancelled tasks at once; worktrees with uncommitted or untracked changes, links, or no matching task are kept. Removal uses `git worktree remove` and `git branch -d`, never force.

## Known limitations / not done

- **AF-02 is partial.** AgentForge does not sandbox workers; it verifies worktrees contain no outbound links and runs git without hooks and user config. A worker process can still read and write anything the user account can. `strict` refuses OpenCode workers and test execution; use a separate account or VM for untrusted tasks. OpenCode keeps your real profile, and in `best_effort` validation runs worker-supplied tests on the host.
- W19/W20 have automated server-side tests; the W19 browser check is still manual.
- The OpenRouter coordinator chat can be launched from the dashboard on Windows only; elsewhere it is a manual command. Cancel and SSE still poll SQLite.
- Only `add_task` touches the cross-process wake file; other state changes are noticed by polling.
- Codex and Claude workers are not implemented.
- The direct OpenRouter and OpenAI-compatible adapters are experimental.
- Coordinator baseline and token/cost savings are not measured. Service and worker RAM/CPU are sampled (see below); the only live samples so far are n=1 and the children RSS looks implausibly high (see benchmark status).
- Job Object limits (`memory_mb`, `job_memory_mb`, `cpu_percent`) have a unit test on this host but enforcement under a real worker load was not exercised; on non-Windows they are reported as unsupported.
- The live smoke runs are n=1 per cell and hit free-tier rate limits.
- Some spec items are not covered; see [PROGRESS.md](PROGRESS.md).

## Files, permissions, and privacy

- Workers start from the selected Git project's committed `HEAD` in isolated worktrees. Commit the files they need before delegating.
- The coordinator reviews and applies accepted changes. AgentForge does not automatically push your repository.
- Coordinator access can be configured as Workspace Only, Custom Access, or Full Access for dashboard-managed sessions, subject to the CLI and operating system permissions.
- Additional coordinator directories do not automatically become worker directories or authorize disclosure of their contents.
- Only delegate necessary source files and task context. Do not share secrets, credentials, or complete private chat histories with external models.
- The dashboard and gateway bind to loopback by default. The native gateway uses local authentication.
- Free-model restrictions do not make Codex or Claude subscriptions free. Anthropic API usage requires explicit approval; provider-reported cost estimates may differ from actual subscription charges.

## Monitoring and measurements

AgentForge records available input, output, and cached token measurements and provider-reported costs. The dashboard refreshes as confirmed measurements arrive. Some clients expose usage only after a turn finishes; unavailable external coordinator statistics remain unknown rather than being estimated.

Local project state and worker worktrees are stored under `.agentforge/`, including `state.sqlite3` and `worktrees/`. The standalone workspace uses its own state directory.

AgentForge aims to reduce unnecessary coordinator workload, but no fixed token-saving or speedup percentage is guaranteed. See [benchmark status](docs/benchmark-status.md) for measured results and limitations.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| Dashboard unavailable | Start the service and open the address printed in the terminal. |
| Coordinator not authorized | Run `codex login status` or `claude auth status`; sign in if necessary. |
| No workers running | Check the mode, project consent, model availability, routing recommendation, and task scope. |
| Native MCP unavailable | Check the registration with `install-native.ps1 -Action status`, then open a new client session. |
| OpenRouter coordinator does not launch | Verify the selected free tool-capable model, API key, and compatible OpenCode version. |
| Worker cannot see files | Ensure the required files are committed to the selected project's `HEAD`. |
| Rate limit or unavailable free route | Inspect the console and choose another eligible free model; do not assume a paid fallback. |

To start without opening a browser or use a different port:

```powershell
.\Start-AgentForge.cmd --no-open
.\Start-AgentForge.cmd --port 8767
```

Use the same port for native integrations and OpenRouter chat when changing the service port.

Enable diagnostic logging with:

```powershell
.\Start-AgentForge.cmd --debug
```

Diagnostic files are written to `workspace/.agentforge/debug/`. Review logs for sensitive project information before sharing them.

## Development and project status

Windows setup and run, from the repository root:

```powershell
git clone https://github.com/Deagles12/agentforge.git; cd agentforge   # no pip install needed (standard library only)
python -m agentforge.cli project-consent D:\git\my-project allow
.\Start-AgentForge.cmd                  # dashboard at http://127.0.0.1:8765
```

Register Codex or Claude Code as described in [Native chat integration](#native-chat-integration-recommended).

```powershell
python -m unittest discover -v                    # full test suite (about 2.5 minutes)
python scripts/benchmark.py                       # fixture benchmark, no model inference; see --help
python scripts/smoke_live.py --fixture            # smoke run with scripted workers
```

`scripts/smoke_live.py` without `--fixture` uses real OpenCode and free OpenRouter models and needs a saved key.

- [Development progress and known limitations](PROGRESS.md)
- [Changelog](CHANGELOG.md)
- [Native integration guide](docs/native-integration.md)
- [Benchmark status](docs/benchmark-status.md)

AgentForge is under active development. Native integrations, model availability, and telemetry depend on the installed clients and providers. The documented QA still has pending authenticated Claude Code, interactive Codex Desktop, and full cross-project monitoring checks. Consult the progress report before relying on those scenarios.

## Feedback

Report bugs or suggest improvements through [GitHub Issues](https://github.com/Deagles12/agentforge/issues). Include the relevant client and AgentForge versions, reproduction steps, and redacted diagnostics.
