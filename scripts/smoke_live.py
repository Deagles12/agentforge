"""Spec section 9 smoke in temporary Git projects: 5 directories + 5 files, then move files by a fixed mapping.

Part A: deterministic script, no model call. Part B: 5 independent subtasks through AgentForge with real OpenCode and
FREE OpenRouter models only, with 1, 3 and 5 workers plus one controlled launch failure. Capped by a wall budget and
stopped at the first quota/rate-limit block. `--fixture` swaps in scripted fake workers (a dry run, labelled fixture).
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentforge.benchmark import Scenario, Task, run_scenario, summary_markdown, write_results  # noqa: E402
from agentforge.routing import recommend_route  # noqa: E402

MAPPING = {f'src/f{i}.txt': f'dir{i}/f{i}.txt' for i in range(1, 6)}


def snapshot(_rng=None) -> dict[str, str]:
    files = {f'src/f{i}.txt': f'content-{i}\n' for i in range(1, 6)}
    return {**files, **{f'dir{i}/.gitkeep': '' for i in range(1, 6)}}


def structure_ok(tree: Path) -> bool:
    return all((tree / dst).read_text() == f'content-{i}\n' and not (tree / src).exists()
               for i, (src, dst) in enumerate(MAPPING.items(), 1))


def part_a() -> dict:
    route = recommend_route('Move files per a fixed mapping', deterministic=True)['route']
    tmp = Path(tempfile.mkdtemp(prefix='agentforge-smoke-'))
    try:
        for path, text in snapshot().items():
            (tmp / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp / path).write_text(text)
        subprocess.run(['git', '-C', str(tmp), 'init', '-q'], check=True)
        for src, dst in MAPPING.items():
            shutil.move(tmp / src, tmp / dst)
        return {'route': route, 'route_is_script': route == 'script', 'structure_ok': structure_ok(tmp), 'model_calls': 0}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def move_scenario(name: str, inject: dict | None = None) -> Scenario:
    tasks = [Task(f'move{i}', f'Move {src} to {dst}: create {dst} with exactly the same content, then delete {src}. Touch nothing else.',
                  [src, dst], lambda t, src=src, dst=dst, i=i: (t / dst).read_text().strip() == f'content-{i}' and not (t / src).exists(),
                  fake={'writes': {dst: f'content-{i}\n'}, 'delete': [src]}) for i, (src, dst) in enumerate(MAPPING.items(), 1)]
    return Scenario(name, snapshot, tasks, inject or {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--fixture', action='store_true', help='dry run with scripted workers instead of real OpenCode')
    ap.add_argument('--budget-s', type=float, default=900)
    ap.add_argument('--only-failure', action='store_true', help='run just the controlled launch-failure scenario')
    args = ap.parse_args()
    mode = 'fixture' if args.fixture else 'live'
    a = part_a()
    print('Part A (deterministic, no model):', a, flush=True)
    deadline = time.monotonic() + args.budget_s
    rows = []
    plan = [('smoke_swarm', 1, {}), ('smoke_swarm', 3, {}), ('smoke_swarm', 5, {}), ('smoke_swarm_controlled_failure', 3, {'move2': 'exit1'})]
    for name, workers, inject in plan[3:] if args.only_failure else plan:
        found = run_scenario(move_scenario(name, inject), mode=mode, workers=workers, repeats=1, deadline=deadline,
                             timeout=min(300, max(30, deadline - time.monotonic())))
        rows += found
        print(name, workers, [(r['status'], r['blocker']) for r in found], flush=True)
        if any(r['status'] == 'blocked' for r in found) and not args.fixture:
            print('Provider blocked the run (quota/rate limit); stopping, no hammering.')
            break
    paths = write_results(rows, ROOT / 'docs' / 'benchmarks', f'smoke-{mode}', {'part_a': a, 'budget_s': args.budget_s})
    print(summary_markdown(rows))
    print('\n'.join(str(p) for p in paths))


if __name__ == '__main__':
    main()
