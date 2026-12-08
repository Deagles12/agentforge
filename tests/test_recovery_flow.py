import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentforge.config import Settings
from agentforge.db import TERMINAL
from agentforge.orchestrator import AgentForge
from agentforge.providers import Model

M1, M2, M3 = (f'openrouter/m{i}:free' for i in (1, 2, 3))
MODELS = [Model('openrouter', m, True) for m in (M1, M2, M3)]

FAKE = r'''
import json, os, pathlib, sys, time
model, state, key = sys.argv[1:4]
st = pathlib.Path(state)
plan = json.loads((st / 'plan.json').read_text())
with (st / 'launches.log').open('a') as f:
    f.write(key + ' ' + model + '\n')
cf = st / ('count-%s-%s' % (key, model.replace('/', '_').replace(':', '_')))
n = int(cf.read_text()) if cf.exists() else 0
cf.write_text(str(n + 1))
(st / ('pid-%s-%d' % (key, n))).write_text(str(os.getpid()))
acts = plan.get(key + '|' + model) or plan.get(key + '|*') or ['ok']
act = acts[min(n, len(acts) - 1)]
def emit(**e):
    print(json.dumps(e), flush=True)
if act != 'hang':
    emit(type='step_start', part={'id': 's%d' % n})
if act == 'rate429':
    emit(type='retry', attempt=1, error={'type': 'provider.rate-limit', 'status': 429})
    time.sleep(30)
elif act == 'auth':
    print('Error: 401 Unauthorized', flush=True); sys.exit(1)
elif act == 'quota':
    emit(type='error', error={'message': 'free-models-per-day exceeded'}); sys.exit(1)
elif act == 'hang':
    print('noise', flush=True); emit(type='retry', error={'status': 500}); time.sleep(60)
elif act == 'tooltext':
    emit(type='text', part={'text': 'src/app.py:401: TODO forbidden-words line 429 unauthorized'})
    emit(type='tool_use', part={'tool': 'grep', 'state': {'output': '403 forbidden 429 rate limit'}})
    sys.exit(1)
elif act in ('err401', 'err429'):
    emit(type='error', error={'name': 'APIError', 'data': {'statusCode': int(act[3:])}})
elif act == 'commit':
    import subprocess
    pathlib.Path('c_%s.txt' % key).write_text('x')
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A'], check=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'c'], check=True)
elif act == 'idle':
    time.sleep(60)
elif act == 'fail':
    pathlib.Path('partial.txt').write_text('half')
    sys.exit(1)
else:
    if act == 'ok':
        pathlib.Path('out_%s.txt' % key).write_text('done')
    emit(type='text', part={'text': 'hi'})
    emit(type='step_finish', part={'id': 'f%d' % n, 'cost': 0.001, 'tokens': {'input': 10, 'output': 5}})
'''


def alive(pid):
    if os.name == 'nt':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class FlowBase(unittest.TestCase):
    POLICY = dict(backoff=[0.05, 0.05, 0.05], jitter=0, startup_timeout=1.0, idle_timeout=1.5,
                  exec_timeout=20, recovery_budget=8, cooldown_seconds=30)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / 'repo'
        env = patch.dict(os.environ, {'AGENTFORGE_REGISTRY': str(Path(tmp.name) / 'registry' / 'projects.json')})  # cooldowns persist next to it
        env.start()
        self.addCleanup(env.stop)
        self.state = Path(tmp.name) / 'state'
        self.repo.mkdir()
        self.state.mkdir()
        (self.state / 'fake.py').write_text(FAKE)
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run([*git, 'init', '-q'], check=True)
        (self.repo / 'a.txt').write_text('a')
        subprocess.run([*git, 'add', '.'], check=True)
        subprocess.run([*git, 'commit', '-qm', 'init'], check=True)
        self.agents = []
        self.plan({})
        self.addCleanup(self.shutdown)
        for target, new in (('_probe', lambda s: (sys.executable, [], MODELS)), ('_worker_command', self.command)):
            p = patch.object(AgentForge, target, new)
            p.start()
            self.addCleanup(p.stop)

    def command(self, executable, flags, model_id, prompt):
        key = re.search(r'Task: (\S+)', prompt).group(1)
        return [sys.executable, str(self.state / 'fake.py'), model_id, str(self.state), key]

    def plan(self, plan):
        (self.state / 'plan.json').write_text(json.dumps(plan))

    def agent(self, policy=None, **settings):
        agent = AgentForge(self.repo, settings=Settings(max_workers=settings.pop('max_workers', 3),
                           recovery={**self.POLICY, **(policy or {})}, **settings))
        self.agents.append(agent)
        return agent

    def shutdown(self):
        for agent in self.agents:
            agent.stop()
            if agent._thread:
                agent._thread.join(10)

    def launches(self):
        log = self.state / 'launches.log'
        return log.read_text().split('\n')[:-1] if log.exists() else []

    def wait_for(self, agent, ids, states=TERMINAL, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if all(agent.store.task(i)['status'] in states for i in ids):
                return
            time.sleep(0.05)
        self.fail({i: agent.store.task(i)['status'] for i in ids})

    def run_one(self, key, agent=None, **kw):
        agent = agent or self.agent(**kw)
        task = agent.enqueue(key, f'{key} do the work')
        agent.start()
        self.wait_for(agent, [task])
        return agent, task, agent.store.task(task)

    def models(self, row):
        return [a['model'] for a in row['attempts']]


class RecoveryFlowTests(FlowBase):
    def test_w01_retry_after_first_failure(self):
        self.plan({'t|*': ['fail', 'ok']})
        agent, task, row = self.run_one('t')
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(len(agent.store.tasks()), 1)
        self.assertEqual(len(row['attempts']), 2)
        self.assertEqual(row['attempts'][0]['category'], 'transient')
        self.assertEqual(row['attempts'][1]['exit_code'], 0)
        self.assertEqual(row['input_tokens'], 10)

    def test_w02_pinned_fallback_after_primary_fails_twice(self):
        self.plan({f't|{M1}': ['fail']})
        _, _, row = self.run_one('t', worker_models=(M1,), worker_fallbacks=(M2,))
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(self.models(row), [M1, M1, M2])

    def test_w03_unavailable_pinned_fallback_does_not_change_model(self):
        self.plan({'t|*': ['fail']})
        _, _, row = self.run_one('t', worker_models=(M1,), worker_fallbacks=('openrouter/zz:free',))
        self.assertEqual(row['status'], 'recovery_exhausted')
        self.assertEqual(set(self.models(row)), {M1})
        self.assertIn('no usable alternative', row['fallback_reason'])

    def test_w03_cooled_down_fallback_uses_healthy_candidate(self):
        self.plan({f't|{M1}': ['fail']})
        agent = self.agent(worker_fallbacks=(M2,))
        agent.cooldowns.trip(f'model:{M2}', 60)
        _, _, row = self.run_one('t', agent)
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(self.models(row), [M1, M1, M3])

    def test_w04_all_fail_exhausts_once(self):
        self.plan({'t|*': ['fail']})
        agent, task, row = self.run_one('t')
        self.assertEqual((row['status'], row['owner']), ('recovery_exhausted', 'coordinator'))
        self.assertEqual(len(row['attempts']), 4)
        self.assertTrue(row['fallback_reason'].startswith('exhausted:'))
        self.assertEqual(len([l for l in agent.store.logs(task) if 'exhausted:' in l['message']]), 1)
        self.assertEqual(len(self.launches()), 4)

    def test_w05_failing_task_does_not_stop_others(self):
        self.plan({'bad|*': ['fail']})
        agent = self.agent()
        ids = [agent.enqueue(k, f'{k} work') for k in ('bad', 'x', 'y')]
        agent.start()
        self.wait_for(agent, ids)
        self.assertEqual([agent.store.task(i)['status'] for i in ids], ['recovery_exhausted', 'completed', 'completed'])

    def test_w06_rate_limit_event_kills_worker_and_trips_only_that_model(self):
        self.plan({f't|{M1}': ['rate429']})
        started = time.time()
        agent, _, row = self.run_one('t')
        self.assertLess(time.time() - started, 15)
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(self.models(row), [M1, M2])
        self.assertEqual(row['attempts'][0]['category'], 'model_rate_limit')
        self.assertTrue(agent.cooldowns.is_open(f'model:{M1}'))
        self.assertFalse(agent.cooldowns.is_open(f'model:{M2}'))
        self.assertFalse(alive(int((self.state / 'pid-t-0').read_text())))

    def test_w07_auth_is_fatal_without_retries(self):
        self.plan({'t|*': ['auth']})
        _, _, row = self.run_one('t')
        self.assertEqual((row['status'], len(row['attempts']), row['error_category']), ('recovery_exhausted', 1, 'auth'))
        self.assertTrue(row['fallback_reason'].startswith('fatal: auth'))

    def test_w07_global_quota_has_no_same_provider_retry(self):
        self.plan({'t|*': ['quota']})
        _, _, row = self.run_one('t')
        self.assertEqual((row['status'], len(row['attempts']), row['error_category']), ('recovery_exhausted', 1, 'global_quota'))

    def test_w08_hung_worker_is_killed_and_recovered(self):
        self.plan({'t|*': ['hang', 'ok']})
        _, _, row = self.run_one('t')
        self.assertEqual(row['status'], 'completed')
        self.assertEqual([a['category'] for a in row['attempts']], ['startup_timeout', None])
        self.assertFalse(alive(int((self.state / 'pid-t-0').read_text())))

    def test_w08_idle_after_progress(self):
        self.plan({'t|*': ['idle', 'ok']})
        _, _, row = self.run_one('t', policy={'startup_timeout': 5, 'idle_timeout': 1})
        self.assertEqual(row['attempts'][0]['category'], 'idle_timeout')
        self.assertEqual(row['status'], 'completed')

    def test_w09_cancel_during_retry_wait(self):
        self.plan({'t|*': ['fail']})
        agent = self.agent(policy={'backoff': [30], 'recovery_budget': 100})
        task = agent.enqueue('t', 't work')
        agent.start()
        self.wait_for(agent, [task], states={'retry_wait'})
        self.assertEqual(agent.cancel_task(task), 'cancelled')
        self.assertEqual(agent.cancel_task(task), 'cancelled')
        time.sleep(0.6)
        row = agent.store.task(task)
        self.assertEqual((row['status'], row['owner'], row['fallback_reason']), ('cancelled', 'worker', None))
        self.assertEqual(len(self.launches()), 1)

    def test_w10_partial_diff_is_preserved(self):
        self.plan({'t|*': ['fail', 'ok']})
        _, task, row = self.run_one('t')
        first, second = row['attempts']
        self.assertNotEqual(first['worktree'], second['worktree'])
        self.assertTrue(first['worktree'].endswith(task) and second['worktree'].endswith(task + '-a2'))
        self.assertEqual(first['base_commit'], second['base_commit'])
        self.assertEqual((Path(first['worktree']) / 'partial.txt').read_text(), 'half')
        self.assertFalse((Path(second['worktree']) / 'partial.txt').exists())
        self.assertEqual(row['worktree'], second['worktree'])

    def test_w10_exhausted_points_to_worktree_with_diff(self):
        self.plan({'t|*': ['fail', 'nochange', 'nochange', 'nochange']})
        _, _, row = self.run_one('t', policy={'same_model_retries': 3})
        self.assertEqual(row['status'], 'recovery_exhausted')
        self.assertEqual(row['worktree'], row['attempts'][0]['worktree'])

    def test_w11_exit_zero_without_changes_is_not_success(self):
        self.plan({'t|*': ['nochange']})
        _, _, row = self.run_one('t')
        self.assertEqual((row['status'], row['error_category']), ('recovery_exhausted', 'invalid_result'))
        self.assertEqual(len(row['attempts']), 4)

    def test_w11_empty_then_changed_completes(self):
        self.plan({'t|*': ['nochange', 'ok']})
        _, _, row = self.run_one('t')
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(row['attempts'][0]['category'], 'invalid_result')

    def test_w21_missing_executable_is_one_fatal_handoff(self):
        def broken(_self):
            raise FileNotFoundError('OpenCode executable not found: opencode')
        with patch.object(AgentForge, '_probe', broken):
            agent, task, row = self.run_one('t')
            time.sleep(0.6)
        row = agent.store.task(task)
        self.assertEqual((row['status'], row['owner'], row['attempts']), ('recovery_exhausted', 'coordinator', []))
        self.assertTrue(row['fallback_reason'].startswith('fatal: config_fatal'))
        self.assertEqual(self.launches(), [])
        self.assertEqual(len([l for l in agent.store.logs(task) if 'fatal:' in l['message']]), 1)

    def test_w23_restart_resumes_retry_wait_within_budget(self):
        self.plan({'t|*': ['fail', 'ok']})
        first = self.agent(policy={'backoff': [1.5], 'recovery_budget': 6})
        task = first.enqueue('t', 't work')
        first.start()
        self.wait_for(first, [task], states={'retry_wait'})
        before = first.store.task(task)
        first.stop()
        first._thread.join(10)
        self.assertEqual(self.launches(), ['t ' + M1])
        second = self.agent(policy={'backoff': [1.5], 'recovery_budget': 6})
        second.start()
        self.wait_for(second, [task])
        row = second.store.task(task)
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(len(row['attempts']), 2)
        self.assertEqual(row['recovery_started_at'], before['recovery_started_at'])
        self.assertEqual(len(self.launches()), 2)

    def test_w24_revoked_delegation_stops_with_fatal_handoff(self):
        self.plan({'t|*': ['fail']})
        agent = self.agent()
        agent.delegation_check = lambda: 'delegation revoked' if self.launches() else None
        _, _, row = self.run_one('t', agent)
        self.assertEqual(row['status'], 'recovery_exhausted')
        self.assertEqual(row['fallback_reason'], 'fatal: permission: delegation revoked')
        self.assertEqual(len(self.launches()), 1)

    def test_recovery_view(self):
        self.plan({'t|*': ['fail']})
        agent = self.agent(policy={'backoff': [30], 'recovery_budget': 100})
        task = agent.enqueue('t', 't work')
        agent.start()
        self.wait_for(agent, [task], states={'retry_wait'})
        view = agent.recovery_view(task)
        self.assertEqual((view['status'], view['attempt'], view['attempts_remaining'], view['fallback_allowed']),
                         ('retry_wait', 1, 3, False))
        self.assertIsNotNone(view['next_retry_at'])
        self.assertEqual(len(view['attempts']), 1)
        agent.cancel_task(task)
        view = agent.recovery_view(task)
        self.assertEqual((view['status'], view['attempts_remaining']), ('cancelled', 0))

    def test_recovery_view_exhausted(self):
        self.plan({'t|*': ['auth']})
        agent, task, _ = self.run_one('t')
        view = agent.recovery_view(task)
        self.assertEqual((view['owner'], view['fallback_allowed'], view['error_category'], view['attempts_remaining']),
                         ('coordinator', True, 'auth', 0))


if __name__ == '__main__':
    unittest.main()
