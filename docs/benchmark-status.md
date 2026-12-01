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
