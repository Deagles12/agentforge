"""Benchmark runner (spec section 10). Every run uses a fresh temporary Git repo and a throwaway state dir.

`fixture` mode runs scripted fake workers (no model inference at all); `live` mode runs the real OpenCode harness
with free OpenRouter models. Rows carry `mode`, so fixture numbers are never mistaken for live ones.
Unknown metrics are None (null), never 0. RAM/CPU: `service_*` is the benchmark process (peak RSS is its lifetime peak,
CPU the delta over the run); `children_*` sums every descendant (workers, git, checks), polled, so a lower bound. Failed and blocked runs stay in every reliability statistic.
"""
from __future__ import annotations

import csv
import json
import os
import random
import re
import shutil
import statistics
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable
from unittest.mock import patch

from .config import Settings
from .credentials import redact
from .db import TERMINAL
from .orchestrator import AgentForge
from .resources import TreeSampler

BLOCKING = {'auth', 'global_quota', 'model_rate_limit', 'model_unavailable', 'config_fatal'}
RECOVERY = dict(backoff=[0.05, 0.05, 0.05], jitter=0, startup_timeout=1.5, idle_timeout=3, exec_timeout=30,
                recovery_budget=20, cooldown_seconds=30)
LIVE_RECOVERY = dict(startup_timeout=90, idle_timeout=120, exec_timeout=240, recovery_budget=240)
MIN_N = 5
DIRECT_BASELINE = 'not measured (requires a coordinator model session)'

FAKE_WORKER = r'''
import json, pathlib, sys
state, key = sys.argv[1:3]
plan = json.loads((pathlib.Path(state) / 'plan.json').read_text())[key]
emit = lambda **e: print(json.dumps(e), flush=True)
emit(type='step_start', part={'id': 's'})
mode = plan.get('mode', 'ok')
if mode == 'quota':
    emit(type='error', error={'message': 'free-models-per-day exceeded'}); sys.exit(1)
for p in plan.get('requires', []):
    if not pathlib.Path(p).exists():
        print('missing prerequisite ' + p, flush=True); sys.exit(1)
if mode == 'ok':
    for p, text in plan.get('writes', {}).items():
        path = pathlib.Path(p); path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
    for p, text in plan.get('append', {}).items():
        with open(p, 'a') as f: f.write(text)
    for p in plan.get('delete', []):
        pathlib.Path(p).unlink()
emit(type='text', part={'text': 'done'})
emit(type='step_finish', part={'id': 'f', 'tokens': plan['tokens']} if 'tokens' in plan else {'id': 'f'})
'''


@dataclass
class Task:
    key: str
    prompt: str
    files: list[str]
    check: Callable[[Path], bool]  # independent acceptance check on the resulting tree
    depends_on: list[str] = field(default_factory=list)
    fake: dict = field(default_factory=dict)  # what the fixture worker does: writes/append/delete/requires/mode


@dataclass
class Scenario:
    name: str
    snapshot: Callable[[random.Random], dict[str, str]]
    tasks: list[Task]
    inject: dict[str, str] = field(default_factory=dict)  # task key -> 'exit1' | 'hang': first launch only
    fixture_only: bool = False
    note: str = ''


def py(tree: Path, code: str) -> bool:
    try:
        return subprocess.run([sys.executable, '-c', code], cwd=tree, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _safe(check: Callable[[Path], bool], tree: Path) -> bool:
    try:
        return bool(check(tree))
    except Exception:
        return False


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=bench', '-c', 'user.email=b@b', *args],
                          capture_output=True, text=True, encoding='utf-8', timeout=60, check=True).stdout.strip()


def _rmtree(path: Path) -> None:
    def fix(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=fix)


@contextmanager
def _isolated(mode: str):
    """Temp dir plus a private registry/home so nothing touches real projects; deleted afterwards."""
    tmp = Path(tempfile.mkdtemp(prefix='agentforge-bench-'))
    env = {'AGENTFORGE_REGISTRY': str(tmp / 'registry' / 'projects.json'), 'AGENTFORGE_HOME': str(tmp / 'home')}
    if mode == 'live':
        env['AGENTFORGE_OPENROUTER_ONLY'] = '1'
    try:
        with patch.dict(os.environ, env):
            os.environ.pop('AGENTFORGE_RUN_ID', None)
            yield tmp
    finally:
        try:
            _rmtree(tmp)
        except OSError:
            pass


def _integrate(agent: AgentForge, repo: Path, task_id: str) -> bool:
    """What the coordinator does after review: accept a clean, non-empty worker diff, copy it in, commit, record."""
    row = agent.store.task(task_id)
    found = agent.acceptance(task_id)
    paths = found.get('changed', [])
    if not paths or found.get('scope_violations'):
        agent.store.record_review(task_id, accepted=False, rework=True)
        return False
    root = Path(row['worktree'])
    for p in paths:
        src, dst = root / p, repo / p
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        elif dst.exists():
            dst.unlink()
    _git(repo, 'add', '-A', '--', *paths)
    _git(repo, 'commit', '-qm', f'integrate {task_id}')
    agent.store.record_review(task_id, accepted=True, rework=False)
    agent.store.record_integration(task_id, commit=_git(repo, 'rev-parse', 'HEAD'))
    agent._wake.set()
    return True


def _sum(attempts: list[dict], key: str):
    values = [a['usage'][key] for a in attempts if a['usage'] and a['usage'].get(key) is not None]
    return sum(values) if values else None


def run_once(scenario: Scenario, *, mode: str, workers: int, repeat: int, seed: int, timeout: float | None = None) -> dict:
    timeout = timeout or (60 if mode == 'fixture' else 300)
    rng = random.Random(f'{seed}:{repeat}')
    row = {'mode': mode, 'inference': 'none (scripted fake workers)' if mode == 'fixture' else 'live OpenCode, free OpenRouter models',
           'scenario': scenario.name, 'workers': workers, 'repeat': repeat, 'seed': seed, 'tasks': len(scenario.tasks)}
    with _isolated(mode) as tmp:
        repo, state = tmp / 'repo', tmp / 'state'
        repo.mkdir(), state.mkdir()
        _git(repo, 'init', '-q')
        for path, text in scenario.snapshot(rng).items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text, encoding='utf-8', newline='\n')
        _git(repo, 'add', '.')
        _git(repo, 'commit', '-qm', 'snapshot')
        with (repo / '.git' / 'info' / 'exclude').open('a') as f:
            f.write('.agentforge/\n')
        (state / 'fake.py').write_text(FAKE_WORKER)
        (state / 'plan.json').write_text(json.dumps({t.key: t.fake for t in scenario.tasks}))
        by_prompt = {t.prompt[:4000].strip(): t.key for t in scenario.tasks}
        launches: dict[str, int] = {}
        real_command = AgentForge._worker_command

        def command(self, executable, flags, model_id, prompt):
            key = next((k for p, k in by_prompt.items() if p in prompt), '?')
            n = launches[key] = launches.get(key, 0) + 1
            kind = scenario.inject.get(key) if n == 1 else None
            if kind == 'exit1':
                return [sys.executable, '-c', 'import sys; sys.exit(1)']
            if kind == 'hang':
                return [sys.executable, '-c', 'import time; time.sleep(30)']
            if mode == 'fixture':
                return [sys.executable, str(state / 'fake.py'), str(state), key]
            return real_command(self, executable, flags, model_id, prompt)

        policy = {**RECOVERY, **(LIVE_RECOVERY if mode == 'live' else {})}
        settings = Settings(max_workers=workers, recovery=policy, openrouter_consent=True)
        agent = AgentForge(repo, settings=settings)
        patches = [patch.object(AgentForge, '_worker_command', command)]
        if mode == 'fixture':
            from .providers import Model
            models = [Model('openrouter', f'openrouter/fixture{i}:free', True) for i in (1, 2, 3)]
            patches.append(patch.object(AgentForge, '_probe', lambda s: (sys.executable, [], models)))
        else:
            from .policy import delegation_denied
            (repo / '.agentforge').mkdir(exist_ok=True)
            settings.save(repo / '.agentforge' / 'settings.json')
            glob = Settings(openrouter_consent=True, native_mode='swarm')
            agent.delegation_check = lambda: delegation_denied(repo, global_settings=glob)
        for p in patches:
            p.start()
        sampler = TreeSampler()
        sampler.start()
        started = time.time()
        ids: dict[str, str] = {}
        handled: set[str] = set()
        accepted = 0
        timed_out = False
        try:
            order = list(scenario.tasks)
            rng.shuffle(order)  # shuffle only tasks without dependencies in the way: enqueue needs predecessors first
            order.sort(key=lambda t: len(t.depends_on))
            for t in order:
                ids[t.key] = agent.enqueue(t.key, t.prompt, depends_on=[ids[d] for d in t.depends_on], files=t.files)
            agent.start()
            while True:
                rows = {k: agent.store.task(i) for k, i in ids.items()}
                for k, r in rows.items():
                    if r['status'] == 'completed' and k not in handled:
                        handled.add(k)
                        accepted += _integrate(agent, repo, ids[k])
                if all(r['status'] in TERMINAL and (r['status'] != 'completed' or k in handled) for k, r in rows.items()):
                    break
                if time.time() - started > timeout:
                    timed_out = True
                    break
                time.sleep(0.1)
            row['duration_s'] = round(time.time() - started, 3)
        finally:
            sampler.stop()
            agent.stop()
            if agent._thread:
                agent._thread.join(15)
            for p in patches:
                p.stop()
        row.update(sampler.result())
        rows = {k: agent.store.task(i) for k, i in ids.items()}
        passed =[_safe(t.check, repo) for t in scenario.tasks]
        passed_by_key = [dict(zip((t.key for t in scenario.tasks), passed))[k] for k in rows]
        attempts = [a for r in rows.values() for a in r['attempts']]
        firsts = [a['started_at'] for a in attempts]
        exhausted = [r for r in rows.values() if r['status'] == 'recovery_exhausted']
        retried = [r for r in rows.values() if len(r['attempts']) > 1]
        detail = lambda r: f"{r['error_category']}: {r['fallback_reason']} | {(r['attempts'][-1]['error'] or '')[-200:] if r['attempts'] else ''}"
        blockers = [detail(r) for r in exhausted if r['error_category'] in BLOCKING]
        total = len(rows)
        row.update(
            success=all(passed), checks_passed=sum(passed), accepted_rate=accepted / total,
            integrated_rate=sum(1 for r in rows.values() if r['integrated_at']) / total,
            recovery_success=(sum(r['status'] == 'completed' for r in retried) / len(retried)) if retried else None,
            fallback_rate=len(exhausted) / total,
            ttfa_s=round(min(firsts) - started, 3) if firsts else None,
            attempts=len(attempts), retries=sum(max(0, len(r['attempts']) - 1) for r in rows.values()),
            input_tokens=_sum(attempts, 'input_tokens'), output_tokens=_sum(attempts, 'output_tokens'),
            cached_input_tokens=_sum(attempts, 'cached_input_tokens'),
            cache_creation_tokens=_sum(attempts, 'cache_creation_tokens'), cost_usd=_sum(attempts, 'cost_usd'),
            models=sorted({a['model'] for a in attempts}) if mode == 'live' else None)
        row['task_states'] = {k: {'check_passed': ok, 'status': r['status'], 'attempts': len(r['attempts']), 'category': r['error_category'],
                                  'models': [a['model'] for a in r['attempts']] if mode == 'live' else None} for (k, r), ok in zip(rows.items(), passed_by_key)}
        row['status'] = 'blocked' if blockers else 'ok' if row['success'] else 'failed'
        why = blockers or [detail(r) for r in exhausted] or (['timeout'] if timed_out else [])
        row['blocker'] = re.sub(r'user_[A-Za-z0-9]{10,}', 'user_<id>', redact('; '.join(why)))[-500:] or None
        if 'duration_s' not in row:
            row['duration_s'] = None
    return row


def run_scenario(scenario: Scenario, *, mode: str = 'fixture', workers: int = 1, repeats: int = 1, seed: int = 0,
                 max_live_runs: int = 3, deadline: float | None = None, timeout: float | None = None) -> list[dict]:
    """Live runs are capped, stop at the first blocked run and respect a monotonic wall `deadline`."""
    if mode not in ('fixture', 'live') or workers not in (1, 3, 5):
        raise ValueError("mode must be 'fixture' or 'live' and workers 1, 3 or 5")
    rows = []
    for repeat in range(1, (repeats if mode == 'fixture' else min(repeats, max_live_runs)) + 1):
        if deadline is not None and time.monotonic() > deadline:
            rows.append(_skipped(scenario, mode, workers, repeat, seed, 'live wall-time budget exhausted'))
            break
        rows.append(run_once(scenario, mode=mode, workers=workers, repeat=repeat, seed=seed, timeout=timeout))
        if mode == 'live' and rows[-1]['status'] == 'blocked':
            break
    return rows


def _skipped(scenario, mode, workers, repeat, seed, why) -> dict:
    return {'mode': mode, 'scenario': scenario.name, 'workers': workers, 'repeat': repeat, 'seed': seed,
            'tasks': len(scenario.tasks), 'status': 'blocked', 'success': False, 'blocker': why, 'duration_s': None}


def percentile(values: list[float], q: float) -> float | None:
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    pos = (len(values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def aggregate(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r['mode'], r['scenario'], r['workers']), []).append(r)
    out = []
    for (mode, scenario, workers), g in groups.items():
        retries = [r['retries'] for r in g if r.get('retries') is not None]
        durations = [r['duration_s'] for r in g]
        out.append({'mode': mode, 'scenario': scenario, 'workers': workers, 'n': len(g),
                    'success_rate': sum(bool(r['success']) for r in g) / len(g),
                    'ok': sum(r['status'] == 'ok' for r in g), 'failed': sum(r['status'] == 'failed' for r in g),
                    'blocked': sum(r['status'] == 'blocked' for r in g),
                    'p50_s': percentile(durations, .5), 'p95_s': percentile(durations, .95),
                    'mean_retries': statistics.fmean(retries) if retries else None,
                    'note': 'insufficient for conclusions (n<%d)' % MIN_N if len(g) < MIN_N else ''})
    return out


def _fmt(value, spec='.2f'):
    return 'n/a' if value is None else format(value, spec)


def summary_markdown(rows: list[dict]) -> str:
    lines = []
    for mode in ('fixture', 'live'):
        part = [a for a in aggregate(rows) if a['mode'] == mode]
        if not part:
            continue
        title = ('Fixture runs (scripted fake workers, no model inference; measures AgentForge plumbing only)'
                 if mode == 'fixture' else 'Live runs (real OpenCode, free OpenRouter models)')
        lines += [f'**{title}**', '', '| Scenario | Workers | n | Success | ok/failed/blocked | p50 s | p95 s | Mean retries | Note |',
                  '|---|---:|---:|---:|---|---:|---:|---:|---|']
        lines += [f"| {a['scenario']} | {a['workers']} | {a['n']} | {a['success_rate']:.0%} | "
                  f"{a['ok']}/{a['failed']}/{a['blocked']} | {_fmt(a['p50_s'])} | {_fmt(a['p95_s'])} | "
                  f"{_fmt(a['mean_retries'])} | {a['note']} |" for a in part]
        lines.append('')
    lines.append(f'direct_baseline: {DIRECT_BASELINE}')
    return '\n'.join(lines)


COLUMNS = ['mode', 'inference', 'scenario', 'workers', 'repeat', 'seed', 'tasks', 'status', 'blocker', 'success',
           'checks_passed', 'accepted_rate', 'integrated_rate', 'recovery_success', 'fallback_rate', 'duration_s',
           'ttfa_s', 'attempts', 'retries', 'input_tokens', 'output_tokens', 'cached_input_tokens',
           'cache_creation_tokens', 'cost_usd', 'service_peak_rss_mb', 'service_cpu_s', 'children_peak_rss_mb',
           'children_cpu_s', 'models']


def write_results(rows: list[dict], out_dir: Path, mode: str, extra: dict | None = None) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = out_dir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{mode}"
    payload = {'mode': mode, 'generated': datetime.now().isoformat(timespec='seconds'), 'direct_baseline': DIRECT_BASELINE,
               **(extra or {}), 'rows': rows, 'summary': aggregate(rows)}
    stem.with_suffix('.json').write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding='utf-8')
    with stem.with_suffix('.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, COLUMNS, extrasaction='ignore')
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ('' if r.get(k) is None else r[k]) for k in COLUMNS})
    return stem.with_suffix('.json'), stem.with_suffix('.csv')


# ---- scenarios -------------------------------------------------------------------------------------------------

def _module(n: int) -> str:
    return f'def f{n}(x):\n    return x + {n}\n'


def _independent(count: int, name: str, inject: dict | None = None) -> Scenario:
    tasks = [Task(f'm{i}', f'In m{i}.py add a function f{i}(x) that returns x + {i}. Change only m{i}.py.', [f'm{i}.py'],
                  lambda t, i=i: py(t, f'import m{i}; assert m{i}.f{i}(1) == {1 + i}'),
                  fake={'writes': {f'm{i}.py': _module(i)}}) for i in range(1, count + 1)]
    return Scenario(name, lambda rng: {'README.md': 'bench\n'}, tasks, inject or {})


def _large() -> Scenario:
    picks = random.Random(0).sample(range(200), 3)
    tasks = [Task(f'v{n}', f'In pkg/mod_{i:03d}.py change VALUE to {1000 + i}. Change only that file.', [f'pkg/mod_{i:03d}.py'],
                  lambda t, i=i: (t / f'pkg/mod_{i:03d}.py').read_text().strip() == f'VALUE = {1000 + i}'
                  and len(list((t / 'pkg').glob('*.py'))) == 200,
                  fake={'writes': {f'pkg/mod_{i:03d}.py': f'VALUE = {1000 + i}\n'}}) for n, i in enumerate(picks)]
    return Scenario('large_repo_200_files', lambda rng: {f'pkg/mod_{i:03d}.py': f'VALUE = {i}\n' for i in range(200)}, tasks)


def scenarios() -> dict[str, Scenario]:
    small = Scenario('small_function', lambda rng: {'util.py': '"""helpers"""\n'}, [Task(
        'slug', 'In util.py add slugify(text): lowercase, spaces to hyphens. Change only util.py.', ['util.py'],
        lambda t: py(t, "from util import slugify; assert slugify('Hello World') == 'hello-world'"),
        fake={'writes': {'util.py': 'def slugify(text):\n    return text.lower().replace(" ", "-")\n'}})])
    bugfix = Scenario('bugfix', lambda rng: {'calc.py': 'def average(xs):\n    return sum(xs) / (len(xs) + 1)\n'}, [Task(
        'fix', 'calc.average divides by len(xs) + 1; fix it to divide by len(xs). Change only calc.py.', ['calc.py'],
        lambda t: py(t, 'from calc import average; assert average([2, 4]) == 3'),
        fake={'writes': {'calc.py': 'def average(xs):\n    return sum(xs) / len(xs)\n'}})])
    dependent = Scenario('dependent_tasks', lambda rng: {'README.md': 'bench\n'}, [
        Task('base', 'Create base.py with base() returning 1. Change only base.py.', ['base.py'],
             lambda t: py(t, 'import base; assert base.base() == 1'), fake={'writes': {'base.py': 'def base():\n    return 1\n'}}),
        Task('derived', 'Create derived.py with derived() returning base.base() + 1 (base.py already exists). Change only derived.py.',
             ['derived.py'], lambda t: py(t, 'import derived; assert derived.derived() == 2'), depends_on=['base'],
             fake={'requires': ['base.py'], 'writes': {'derived.py': 'import base\n\n\ndef derived():\n    return base.base() + 1\n'}})])
    tests = Scenario('test_writing', lambda rng: {'mathx.py': 'def add(a, b):\n    return a + b\n'}, [Task(
        'tests', 'Write test_mathx.py with at least two unittest tests for mathx.add. Change only test_mathx.py.', ['test_mathx.py'],
        lambda t: py(t, 'import unittest, test_mathx; r = unittest.TextTestRunner(verbosity=0).run('
                        'unittest.defaultTestLoader.loadTestsFromModule(test_mathx)); assert r.wasSuccessful() and r.testsRun >= 2'),
        fake={'writes': {'test_mathx.py': 'import unittest\nfrom mathx import add\n\n\nclass T(unittest.TestCase):\n'
                         '    def test_a(self):\n        self.assertEqual(add(1, 2), 3)\n\n'
                         '    def test_b(self):\n        self.assertEqual(add(-1, 1), 0)\n'}})])
    nochange = Scenario('worker_exits_0_without_changes', lambda rng: {'util.py': '"""helpers"""\n'}, [Task(
        'noop', 'In util.py add slugify(text). Change only util.py.', ['util.py'], lambda t: py(t, 'import util; util.slugify'),
        fake={'mode': 'nochange'})], fixture_only=True, note='negative control: success is expected to be 0%')
    startup = _independent(3, 'controlled_startup_failure', {'m2': 'hang'})
    startup.fixture_only = True
    items = [small, bugfix, _independent(3, 'independent_3'), _independent(5, 'independent_5'), dependent, tests, _large(),
             _independent(3, 'controlled_worker_failure', {'m2': 'exit1'}), startup, nochange]
    return {s.name: s for s in items}
