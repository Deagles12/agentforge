import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentforge.config import Settings
from agentforge.db import Store
from agentforge.orchestrator import compute_acceptance
from agentforge.validation import parse_spec, run_specs, validate_test_modules
from tests.test_recovery_flow import FAKE, FlowBase, M1, M2

USAGE_FAIL = FAKE.replace("elif act == 'idle':", "elif act == 'usagefail':\n    emit(type='step_finish', part={'id': 'u%d' % n, "
                          "'cost': 0.001, 'tokens': {'input': 10, 'output': 5}})\n    sys.exit(1)\nelif act == 'idle':")


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                          capture_output=True, text=True, check=True).stdout.strip()


class StoreGraphTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 's.sqlite3')

    def finish(self, task, **kw):
        self.store.update_task(task, status='completed')
        self.store.record_review(task, accepted=True, rework=False)

    def test_retry_keeps_id_unblocks_dependents_and_keeps_numbering(self):
        t = self.store.add_task('t', 'p')
        child = self.store.add_task('c', 'p', depends_on=[t])
        grand = self.store.add_task('g', 'p', depends_on=[child])
        a = self.store.begin_attempt(t, 'm')
        self.store.mark_recovery_exhausted(t, a['generation'], 'x', 'transient')
        self.store.claim_ready_tasks(3)
        self.assertEqual((self.store.task(child)['status'], self.store.task(grand)['status']), ('blocked', 'blocked'))
        self.assertEqual(self.store.change_task(t, 'retry'), t)
        row = self.store.task(t)
        with self.store.connect() as db:
            counter = db.execute('SELECT attempts FROM tasks WHERE id=?', (t,)).fetchone()[0]
        self.assertEqual((row['status'], row['owner'], counter, row['error'], row['fallback_reason']),
                         ('queued', 'worker', 0, None, None))
        self.assertEqual(len(row['attempts']), 1)
        self.assertEqual((self.store.task(child)['status'], self.store.task(grand)['status']), ('queued', 'queued'))
        self.assertEqual(self.store.begin_attempt(t, 'm')['number'], 2)
        with self.assertRaises(ValueError):
            self.store.change_task(t, 'retry')

    def test_dependency_needs_integration_unless_completed_mode(self):
        t = self.store.add_task('t', 'p')
        child = self.store.add_task('c', 'p', depends_on=[t])
        self.finish(t)
        self.assertEqual(self.store.ready_tasks(5), [])
        self.assertEqual(self.store.claim_ready_tasks(3), [])
        self.store.record_integration(t, commit='abc')
        self.assertEqual([r['id'] for r in self.store.claim_ready_tasks(3)], [child])
        self.assertEqual(self.store.task(t)['integrated_commit'], 'abc')

    def test_completed_mode_and_non_code_kinds(self):
        t = self.store.add_task('t', 'p')
        r = self.store.add_task('r', 'p', task_kind='research')
        c1 = self.store.add_task('c1', 'p', depends_on=[t])
        c2 = self.store.add_task('c2', 'p', depends_on=[r])
        self.store.update_task(t, status='completed')
        self.store.update_task(r, status='completed')
        self.assertEqual([x['id'] for x in self.store.ready_tasks(5)], [c2])
        self.store.set_control('dependency_ready', 'completed')
        self.assertEqual({x['id'] for x in self.store.ready_tasks(5)}, {c1, c2})

    def test_cross_session_dependency_rejected(self):
        a, b = self.store.begin_run('a'), self.store.begin_run('b')
        pa = self.store.add_task('p', 'p', run_id=a)
        self.store.add_task('ok', 'p', depends_on=[pa], run_id=a)
        with self.assertRaisesRegex(ValueError, 'cross-session dependency not allowed'):
            self.store.add_task('x', 'p', depends_on=[pa], run_id=b)
        with self.assertRaisesRegex(ValueError, 'cross-session'):
            self.store.add_task('x', 'p', depends_on=[pa])
        with self.assertRaises(ValueError):
            self.store.add_task('x', 'p', depends_on=['nope'], run_id=a)

    def test_cancel_run_pause_and_fairness(self):
        a, b = 'run-a', 'run-b'
        a_ids = [self.store.add_task(f'a{i}', 'p', run_id=a) for i in range(3)]
        b_ids = [self.store.add_task(f'b{i}', 'p', run_id=b) for i in range(2)]
        self.assertEqual({r['run_id'] for r in self.store.claim_ready_tasks(2)}, {a, b})
        self.store.set_run_paused(a, True)
        self.assertEqual(self.store.paused_runs(), {a})
        self.assertEqual({r['run_id'] for r in self.store.claim_ready_tasks(5)}, {b})
        running_a = a_ids[0]
        self.assertEqual(set(self.store.cancel_run_tasks(a)), set(a_ids))
        self.assertEqual(self.store.task(running_a)['cancel_requested'], 1)
        self.assertEqual({self.store.task(i)['status'] for i in a_ids[1:]}, {'cancelled'})
        self.assertEqual({self.store.task(i)['status'] for i in b_ids}, {'starting'})
        self.store.set_run_paused(a, False)
        self.assertEqual(self.store.paused_runs(), set())

    def test_validation_states(self):
        t = self.store.add_task('t', 'p')
        for state in ('not_requested', 'passed', 'failed', 'timed_out', 'skipped'):
            self.store.record_validation(t, state)
            self.assertEqual(self.store.task(t)['validation_status'], state)
        with self.assertRaises(ValueError):
            self.store.record_validation(t, 'maybe')
        run = self.store.begin_run('p')
        for state in ('failed', 'timed_out', 'passed'):
            self.store.record_validation(self.store.add_task('x', 'p', run_id=run), state)
        self.assertEqual(self.store.run_stages(run)['tests_failed'], 2)


class ValidationAdapterTests(unittest.TestCase):
    def test_allow_list(self):
        self.assertEqual(parse_spec('tests.test_a'), ('unittest', 'tests.test_a'))
        self.assertEqual(parse_spec('pytest:tests/test_a.py::T::test_x[1]'), ('pytest', 'tests/test_a.py::T::test_x[1]'))
        self.assertEqual(parse_spec('npm:test:unit'), ('npm', 'test:unit'))
        for bad in ('--rm', 'pytest:--rm', 'pytest:../x.py', 'pytest:a/../b', 'pytest:/etc/x', 'pytest:C:\\x.py', 'pytest:C:/x',
                    'pytest:\\x', 'pytest:a b', 'pytest:', 'npm:', 'npm:--x y', 'npm:' + 'a' * 41, 'npm:a;b', 'make:x', 'pytest:x;y', 5):
            with self.assertRaises(ValueError, msg=str(bad)):
                validate_test_modules([bad])

    def test_runners_skipped_when_unavailable(self):
        with tempfile.TemporaryDirectory() as folder, patch('agentforge.validation.importlib.util.find_spec', return_value=None), \
                patch('agentforge.validation.shutil.which', return_value=None):
            state, out = run_specs(Path(folder), ['pytest:tests/x.py', 'npm:test'])
        self.assertEqual(state, 'skipped')
        self.assertIn('pytest is not installed', out)
        self.assertIn('npm is not installed', out)

    def test_npm_requires_package_json(self):
        with tempfile.TemporaryDirectory() as folder, patch('agentforge.validation.shutil.which', return_value='npm'):
            state, out = run_specs(Path(folder), ['npm:test'])
        self.assertEqual(state, 'skipped')
        self.assertIn('package.json', out)

    def test_pass_fail_and_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            tests = Path(folder) / 'tests'
            tests.mkdir()
            (tests / '__init__.py').write_text('')
            (tests / 'test_ok.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_a(self): pass\n')
            (tests / 'test_bad.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_a(self): self.fail("x")\n')
            (tests / 'test_slow.py').write_text('import time,unittest\nclass T(unittest.TestCase):\n def test_a(self): time.sleep(30)\n')
            self.assertEqual(run_specs(Path(folder), ['tests.test_ok'])[0], 'passed')
            self.assertEqual(run_specs(Path(folder), ['tests.test_ok', 'tests.test_bad'])[0], 'failed')
            started = time.time()
            self.assertEqual(run_specs(Path(folder), ['tests.test_slow'], timeout=1)[0], 'timed_out')
            self.assertLess(time.time() - started, 10)
            with patch('agentforge.validation.importlib.util.find_spec', return_value=None):
                self.assertEqual(run_specs(Path(folder), ['tests.test_ok', 'pytest:x.py'])[0], 'skipped')


class AcceptanceTests(unittest.TestCase):
    def test_scope_violations_include_untracked_and_committed(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            git(repo, 'init', '-q')
            (repo / 'src').mkdir()
            (repo / 'src' / 'a.py').write_text('a')
            (repo / 'b.txt').write_text('b')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'i')
            base = git(repo, 'rev-parse', 'HEAD')
            (repo / 'src' / 'a.py').write_text('a2')
            (repo / 'src' / 'new.py').write_text('n')
            (repo / 'stray.txt').write_text('s')
            (repo / 'b.txt').write_text('b2')
            git(repo, 'add', 'b.txt')
            git(repo, 'commit', '-qm', 'c')
            result = compute_acceptance(repo, base, ['src/'])
            self.assertEqual(result['changed'], ['b.txt', 'src/a.py', 'src/new.py', 'stray.txt'])
            self.assertEqual(result['scope_violations'], ['b.txt', 'stray.txt'])
            self.assertEqual(result['untracked'], ['src/new.py', 'stray.txt'])
            self.assertEqual(compute_acceptance(repo, base, ['src/a.py', 'src/new.py', 'stray.txt', 'b.txt'])['scope_violations'], [])
            self.assertEqual(compute_acceptance(repo, base, [])['scope_violations'], [])


class DagFlowTests(FlowBase):
    def setUp(self):
        super().setUp()
        (self.state / 'fake.py').write_text(USAGE_FAIL)

    def integrate(self, agent, task):
        worktree = Path(agent.store.task(task)['worktree'])
        git(worktree, 'add', '-A')
        git(worktree, 'commit', '-qm', task)
        commit = git(worktree, 'rev-parse', 'HEAD')
        agent.store.record_review(task, accepted=True, rework=False)
        agent.store.record_integration(task, commit=commit)
        return commit

    def test_w15_retry_same_id_then_successor_starts_from_integrated_commit(self):
        self.plan({'t1|*': ['fail']})
        agent = self.agent()
        t1 = agent.enqueue('t1', 't1 work')
        t2 = agent.enqueue('t2', 't2 work', depends_on=[t1])
        agent.start()
        self.wait_for(agent, [t1, t2])
        self.assertEqual((agent.store.task(t1)['status'], agent.store.task(t2)['status']), ('recovery_exhausted', 'blocked'))
        self.plan({'t1|*': ['ok']})
        self.assertEqual(agent.store.change_task(t1, 'retry'), t1)
        agent.start()
        self.wait_for(agent, [t1], states={'completed'})
        row = agent.store.task(t1)
        self.assertEqual([a['number'] for a in row['attempts']], [1, 2, 3, 4, 5])
        self.assertEqual(agent.recovery_view(t1)['attempt'], 1)
        time.sleep(1.5)
        self.assertEqual(agent.store.task(t2)['status'], 'queued')
        self.assertEqual(self.launches().count('t2 ' + M1), 0)
        head = git(self.repo, 'rev-parse', 'HEAD')
        commit = self.integrate(agent, t1)
        self.assertNotEqual(commit, head)
        self.wait_for(agent, [t2])
        second = agent.store.task(t2)
        self.assertEqual((second['status'], second['base_commit']), ('completed', commit))
        self.assertTrue((Path(second['worktree']) / 'out_t1.txt').exists())
        self.assertTrue(any('integrated commit' in log['message'] for log in agent.store.logs(t2)))

    def test_unreachable_integrated_commit_falls_back_to_head(self):
        agent = self.agent()
        t1 = agent.enqueue('t1', 't1 work')
        t2 = agent.enqueue('t2', 't2 work', depends_on=[t1])
        agent.start()
        self.wait_for(agent, [t1], states={'completed'})
        agent.store.record_review(t1, accepted=True, rework=False)
        agent.store.record_integration(t1, commit='f' * 40)
        self.wait_for(agent, [t2])
        self.assertEqual(agent.store.task(t2)['base_commit'], git(self.repo, 'rev-parse', 'HEAD'))
        self.assertTrue(any('not reachable' in log['message'] for log in agent.store.logs(t2)))

    def test_completed_mode_starts_successor_without_integration(self):
        agent = self.agent(dependency_ready='completed')
        t1 = agent.enqueue('t1', 't1 work')
        t2 = agent.enqueue('t2', 't2 work', depends_on=[t1])
        agent.start()
        self.wait_for(agent, [t1, t2])
        self.assertEqual(agent.store.task(t2)['status'], 'completed')
        with self.assertRaises(ValueError):
            Settings(dependency_ready='soon')

    def test_runs_are_paused_and_cancelled_independently(self):
        agent = self.agent()
        a, b = agent.store.begin_run('a'), agent.store.begin_run('b')
        agent.store.set_run_paused(a, True)
        a1 = agent.enqueue('a1', 'a1 work', run_id=a)
        b1 = agent.enqueue('b1', 'b1 work', run_id=b)
        self.assertEqual((agent.store.task(a1)['run_id'], agent.store.task(b1)['run_id']), (a, b))
        agent.start()
        self.wait_for(agent, [b1])
        self.assertEqual(agent.store.task(a1)['status'], 'queued')
        agent.store.set_run_paused(a, False)
        self.wait_for(agent, [a1])
        self.assertEqual(agent.store.task(a1)['status'], 'completed')
        agent.store.set_run_paused(a, True)
        agent.store.set_run_paused(b, True)
        a2, b2 = agent.enqueue('a2', 'a2 work', run_id=a), agent.enqueue('b2', 'b2 work', run_id=b)
        self.assertEqual(agent.cancel_run(a), [a2])
        self.assertEqual((agent.store.task(a2)['status'], agent.store.task(b2)['status']), ('cancelled', 'queued'))

    def test_enqueue_after_start_is_picked_up_quickly(self):
        agent = self.agent()
        agent.start()
        time.sleep(0.3)
        began = time.time()
        task = agent.enqueue('t', 't work')
        while agent.store.task(task)['status'] == 'queued' and time.time() - began < 3:
            time.sleep(0.02)
        self.assertLess(time.time() - began, 0.9)

    def test_scope_violations_are_recorded_and_logged(self):
        agent = self.agent()
        inside = agent.enqueue('t', 't work', files=['out_t.txt'])
        agent.start()
        self.wait_for(agent, [inside])
        self.assertEqual(agent.acceptance(inside), {'changed': ['out_t.txt'], 'scope_violations': [], 'untracked': ['out_t.txt']})
        outside = agent.enqueue('u', 'u work', files=['src/'])
        self.wait_for(agent, [outside])
        self.assertEqual(agent.store.task(outside)['status'], 'completed')
        self.assertEqual(agent.acceptance(outside)['scope_violations'], ['out_u.txt'])
        self.assertTrue(any(log['level'] == 'WARNING' and 'out_u.txt' in log['message'] for log in agent.store.logs(outside)))

    def test_skipped_validation_completes_but_is_not_verified(self):
        agent = self.agent()
        task = agent.enqueue('t', 't work', tests=['pytest:tests/x.py'])
        with patch('agentforge.validation.importlib.util.find_spec', return_value=None):
            agent.start()
            self.wait_for(agent, [task])
        row = agent.store.task(task)
        self.assertEqual((row['status'], row['validation_status']), ('completed', 'skipped'))

    def test_w16_usage_is_attributed_to_each_attempts_model(self):
        self.plan({f't|{M1}': ['usagefail']})
        agent, task, row = self.run_one('t', worker_models=(M1,), worker_fallbacks=(M2,))
        self.assertEqual((row['status'], self.models(row)), ('completed', [M1, M1, M2]))
        self.assertEqual([a['usage']['input_tokens'] for a in row['attempts']], [10, 10, 10])
        by_model = {}
        for point in agent.store.usage_series():
            if point['task_id'] == task:
                by_model[point['model']] = by_model.get(point['model'], 0) + point.get('input_tokens', 0)
        self.assertEqual(by_model, {M1: 20, M2: 10})
        self.assertEqual(row['input_tokens'], sum(a['usage']['input_tokens'] for a in row['attempts']))


if __name__ == '__main__':
    unittest.main()
