# AgentForge usage check

Updated 2026-12-02. This is a small synthetic smoke test, not a savings claim.

## OpenCode worker arm

Three independent helper tasks ran concurrently in separate Git worktrees on the discovered free `opencode/big-pickle` model. Each task changed only its scoped module; all three targeted unittest modules passed, and the assembled source passed the combined three-test suite. Codex review history records 3 accepted, 0 rework. OpenCode reported an actual provider cost of `$0.00`.

| Task | Input tokens including cache | Output tokens | Target test |
|---|---:|---:|---|
| Percentage formatter | 164,115 | 799 | passed |
| Duration formatter | 310,080 | 912 | passed |
| Slug helper | 340,473 | 2,110 | passed |
| **Total** | **814,668** | **3,821** | **3/3 passed** |

The provider emitted 33 step-finish usage events. Cached input is included above because it is still model context processed. The large context overhead on these tiny tasks is a reason to keep worker scopes narrow and to avoid routing routine commands through a model. AgentForge stores the measured cache reads in per-model history for future routing.

## Codex comparison

A valid paired Codex baseline could not be completed. Three `codex exec` attempts were blocked by the CLI sandbox before reading or changing the synthetic repository. Their reported 186,658 input tokens and 911 output tokens are failed setup attempts and are excluded from any savings calculation. No 60–80% savings claim is supported by this run.

## Next measurement

Capture future real tasks through AgentForge and Codex, including Codex decomposition and review usage, then compare the same acceptance criteria and record rework. The current CLI restriction must be resolved before a fair paired Codex baseline can run. AgentForge keeps unknown usage blank and will not estimate a savings percentage.

## AgentForge 2.0 stage E (2026-12-08)

Runner: `agentforge/benchmark.py`; CLI `scripts/benchmark.py`; smoke `scripts/smoke_live.py`; tests `tests/test_benchmark.py`. Raw rows (JSON + CSV, per-run) are in `docs/benchmarks/`. Every row carries `mode` (`fixture` or `live`); the two are never mixed in a table. This section makes no savings claim.

### Methodology

- Each run: fresh temporary Git repo from the same snapshot, private `AGENTFORGE_REGISTRY`/`AGENTFORGE_HOME`, deleted afterwards. Nothing touches the Desktop or a real project.
- The runner plays the coordinator: it enqueues tasks, then copies each completed, in-scope worktree diff into the repo, commits, and records review and integration (so dependent tasks start from the integrated commit). Success means every task's independent acceptance check passes on the resulting tree.
- Unknown metrics are `null` (CSV: empty). Failed and blocked runs stay in every rate. `blocked` means a recovery-exhausted task with a provider/config category (429, quota, auth, missing executable); `failed` means the acceptance check failed.
- n < 5 is flagged "insufficient for conclusions". Percentiles are linear-interpolated over all runs with a duration.
- RAM/CPU: `agentforge/resources.py` samples with ctypes (no `psutil`; Windows only). Columns `service_peak_rss_mb`, `service_cpu_s`, `children_peak_rss_mb`, `children_cpu_s`; `null` means unknown. `children_peak_rss_mb` is the peak concurrent sum of current working sets of live descendants (max over polls; shared pages are counted per process, so it can overstate). `children_cpu_s` sums per-process CPU. Children are polled, so both are lower bounds. Rows measured before this fix summed per-process peaks over every process seen and are invalid for that column. The files dated 2026-12-08 04:xx predate this and still carry the older `ram_mb`/`cpu_s` columns, null there.

### Fixture results (scripted fake workers; NO model inference; measures AgentForge plumbing, not model quality)

Repeats = 5, seed 0, workers 1/3/5, file `docs/benchmarks/20261208-041521-fixture.json|csv`. 135 runs, 134 reached their expected outcome.

| Scenario | Workers | n | Success | p50 s | p95 s | Mean retries |
|---|---:|---:|---:|---:|---:|---:|
| small_function | 1 / 3 / 5 | 5 each | 100% | 1.02 / 1.14 / 1.01 | 1.15 / 1.28 / 1.09 | 0 |
| bugfix | 1 / 3 / 5 | 5 each | 100% | 1.03 / 1.02 / 1.03 | 1.07 / 1.05 / 1.14 | 0 |
| independent_3 | 1 / 3 / 5 | 5 each | 100% / 100% / 80% (1 blocked) | 3.04 / 1.72 / 1.71 | 3.19 / 1.83 / 1.84 | 0 |
| independent_5 | 1 / 3 / 5 | 5 each | 100% | 5.22 / 2.60 / 3.30 | 5.38 / 2.81 / 4.91 | 0 |
| dependent_tasks | 1 / 3 / 5 | 5 each | 100% | 2.05 / 2.02 / 2.03 | 2.09 / 2.10 / 2.11 | 0 |
| test_writing | 1 / 3 / 5 | 5 each | 100% | 1.02 / 1.02 / 1.00 | 1.33 / 1.03 / 1.14 | 0 |
| large_repo_200_files (3 narrow tasks) | 1 / 3 / 5 | 5 each | 100% | 3.57 / 1.96 / 2.09 | 3.65 / 2.09 / 2.95 | 0 |
| controlled_worker_failure (first launch of one task exits 1) | 1 / 3 / 5 | 5 each | 100% (recovered every time) | 3.81 / 1.96 / 2.17 | 3.84 / 2.01 / 2.37 | 1 |
| controlled_startup_failure (first launch of one task never starts) | 1 / 3 / 5 | 5 each | 100% (recovered via startup timeout) | 5.12 / 2.96 / 2.95 | 5.49 / 3.15 / 3.33 | 1 |
| worker_exits_0_without_changes (negative control) | 1 / 3 / 5 | 5 each | 0% by design (`invalid_result`, 4 attempts, handed off) | 2.71 / 2.75 / 2.73 | 3.00 / 2.79 / 2.81 | 3 |

Durations include the scheduler's 1 s polling tick, so one-task scenarios cluster near 1 s. The one blocked run (independent_3, 5 workers, repeat 4) is a real finding, not a fixture artefact: a task ended `recovery_exhausted` with `config_fatal: Worktree path escaped selected workspace`. In a 55-run follow-up at 5 workers (not saved) it did not recur, so it is rare (about 1 in 190 runs) and intermittent. Suspect `is_within()` in `agentforge/config.py` calling `Path.resolve()` on a not-yet-created worktree path while sibling workers create `.agentforge/worktrees` concurrently (Windows); not investigated further here.

### Live results (real OpenCode 2.4.3, free OpenRouter models only, n = 1 per cell)

Task: move 5 files into 5 directories by a fixed mapping (5 independent subtasks, one per file). Part A (deterministic script, no model call, `recommend_route(deterministic=True) == 'script'`, structure verified) passed. Files: `docs/benchmarks/20261208-043056-smoke-live.*` (workers 1, 3, 5), `20261208-043244-smoke-live.*` (controlled failure).

| Run | Workers | Status | Tasks passing check | Wall s | Attempts (retries) | Input / output tokens (incl. cache) | Cost |
|---|---:|---|---:|---:|---:|---|---|
| smoke_swarm | 1 | ok | 5/5 | 215.6 | 12 (7) | 1,045,481 / 2,574 | 0.0 reported |
| smoke_swarm | 3 | ok | 5/5 | 70.7 | 16 (11) | 790,600 / 1,943 | 0.0 reported |
| smoke_swarm | 5 | blocked | 4/5 | 63.4 | 19 (14) | 731,912 / 2,129 | 0.0 reported |
| smoke_swarm_controlled_failure (move2's first launch forced to exit 1) | 3 | ok | 5/5 | 101.3 | 13 (8) | 724,723 / 2,253 | 0.0 reported |

Models used across attempts: `google/gemma-4-26b-a4b-it:free`, `google/gemma-4-31b-it:free`, `liquid/lfm-3-1.7b:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`. Nearly every run was dominated by free-tier 429s (`free_tier_per_minute`): most tasks needed 3-4 attempts across model switches and the working model was almost always the nemotron one. The 5-worker run was blocked: `move5` exhausted all 4 attempts on `model_rate_limit` (4 other tasks completed and passed). The runner stopped after that block as designed; the controlled-failure run was then executed separately and recovered. The injected exit-1 launch cannot be told apart from the 429 retries in the same task (3 attempts); the retry/switch itself is proven deterministically in the fixture rows above.

Earlier live attempts, kept in `docs/benchmarks/20261208-042405-smoke-live.*` and not counted above: workers 1 was marked failed with 0/5 checks although 4 tasks were integrated, because my first acceptance check required exact trailing-newline equality (check bug, fixed to compare stripped content); workers 3 in that file was blocked on 429. A still earlier invocation crashed in the check code after its live runs and wrote no file. Live runs per cell were therefore up to 3 (cap respected); total live wall about 10-11 minutes.

### Not measured

- Codex/Claude coordinator baseline: `direct_baseline: not measured (requires a coordinator model session)`.
- No token or cost savings claim. Token counts above include cached input (86-94% of it) and come from OpenCode usage events; the provider reports cost 0.0 for free models, which says nothing about a paid comparison.
- Local models, other worker harnesses (openrouter-direct, openai-compatible), and any direct-vs-OpenCode comparison.
- RAM/CPU in the earlier 04:xx files (recorded before ctypes sampling existed; see the live section below for newer rows), live runs of the other scenarios (bugfix, 200-file repo, dependent, test-writing), and live n >= 5 per cell (free-tier limits and the 15-minute budget).
- Fixture tokens/cost are null by design (fake workers report no usage).

### Findings

1. Free OpenRouter models are heavily rate limited: recovery policy rotated models and eventually finished 3 of 4 live runs, but wall time was 1-3.5 minutes for five one-line file moves and one 5-worker run was exhausted.
2. Rare Windows-only `Worktree path escaped selected workspace` fatal at 5 workers (see above).
3. Small tasks consumed about 145-210k input tokens per task including failed attempts (mostly cached context), consistent with the earlier 2026-12-02 check.

## Live smoke re-run, 2026-12-08 (live; n = 1 per cell; not comparable to fixture rows)

Same `smoke_swarm` task (5 independent file moves) via `scripts/smoke_live.move_scenario`, real OpenCode, free OpenRouter models only, throwaway repo with a private registry and project consent granted inside that temp project only. The saved OpenRouter key was already present in the credential store (not entered or read by me). The script's fixed plan runs 1/3/5/failure, so I drove one cell at a time with a scratch wrapper around `run_scenario` and `write_results` (no repo file changed). Raw files: `docs/benchmarks/20261208-073137-smoke-live-w1.json|csv`, `20261208-073316-smoke-live-w3.json|csv`.

| Workers | Status | Tasks passing check | Wall s | Attempts (retries) | Input / output tokens (incl. cache) | Cost | service peak RSS MB / CPU s | children peak RSS MB / CPU s |
|---:|---|---:|---:|---:|---|---|---|---|
| 1 | ok | 5/5 | 215.1 | 12 (7) | 686,620 / 2,100 | 0.0 reported | 33.2 / 68.47 | 8887.1 / 109.53 |
| 3 | blocked | 4/5 | 93.2 | 16 (11) | 631,059 / 1,479 | 0.0 reported | 33.6 / 36.03 | 11512.5 / 164.55 |

- Retry/fallback evidence (real, from the attempts table): in the 1-worker run three tasks needed 3-4 attempts with `model_rate_limit` across 3-4 models before completing; two completed first try. In the 3-worker run `move4` exhausted 4 attempts on `model_rate_limit` (`recovery_exhausted`, handed to the coordinator; the OpenRouter message pointed at the free-tier/BYOK limits) while three others needed 3-4 attempts. Models seen in both runs: gemma-4-26b, gemma-4-31b, lfm-3-1.7b, nemotron-3-nano (all `:free`).
- Tokens and cost are as OpenCode reported them; cached input is 91% (w1) and 90% (w3) of input. Cost 0.0 for free models says nothing about a paid comparison.
- RAM/CPU: first live rows with the ctypes sampler. Service values are plausible. The children peak RSS (8.9 and 11.5 GB) is not trusted: it is far larger than the machine's likely working set for these workers and may double-count shared or mapped memory; treat it as unverified until the sampler is checked against Task Manager. Children values are polled lower bounds in design, which this contradicts, so no conclusion is drawn.
- INVALID children peak RSS: the 8887.1 and 11512.5 values above were measured with the old sampler, which summed the peak working set of every process seen during the run (many short-lived git/check subprocesses), so it overcounts. Ignore that column for these two rows; the raw JSON/CSV are left unchanged. Service values and children CPU are unaffected.
- The 5-worker scenario and the controlled-failure scenario were NOT run: the 3-worker run was rate limited, and the task said not to escalate.
- n = 1 per cell: no performance, speed-up or reliability conclusion. The 1-worker pass versus 3-worker block reflects free-tier rate limits on that day, not worker-count scaling. Earlier 04:xx runs above are likewise separate samples.
