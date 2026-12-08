"""Run benchmark scenarios and save raw rows (JSON + CSV) under docs/benchmarks/.

python scripts/benchmark.py                      # fixture: all scenarios, workers 1/3/5, 5 repeats
python scripts/benchmark.py --mode live --scenario independent_3 --workers 3   # real OpenCode, free models, capped
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentforge.benchmark import run_scenario, scenarios, summary_markdown, write_results  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=('fixture', 'live'), default='fixture')
    ap.add_argument('--scenario', action='append', help='scenario name (repeatable); default all')
    ap.add_argument('--workers', type=int, action='append', choices=(1, 3, 5))
    ap.add_argument('--repeats', type=int, default=5)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--live-budget-s', type=float, default=900)
    args = ap.parse_args()
    chosen = scenarios()
    names = args.scenario or [n for n, s in chosen.items() if args.mode == 'fixture' or not s.fixture_only]
    deadline = time.monotonic() + args.live_budget_s
    rows = []
    for name in names:
        for workers in args.workers or (1, 3, 5):
            rows += run_scenario(chosen[name], mode=args.mode, workers=workers, repeats=args.repeats, seed=args.seed, deadline=deadline)
            print(f'{name} workers={workers}: {[r["status"] for r in rows if r["scenario"] == name and r["workers"] == workers]}', flush=True)
    paths = write_results(rows, ROOT / 'docs' / 'benchmarks', args.mode, {'repeats': args.repeats, 'seed': args.seed})
    print(summary_markdown(rows))
    print('\n'.join(str(p) for p in paths))


if __name__ == '__main__':
    main()
