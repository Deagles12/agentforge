import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge import projects
from agentforge.config import Settings
from agentforge.db import Store
from agentforge.native import NativeGateway
from tests.test_recovery_flow import FlowBase

A, B, C = 'a' * 32, 'b' * 32, 'c' * 32
ACTIVE = ('starting', 'running', 'testing')


def make_repo(path):
    path.mkdir()
    git = ['git', '-C', str(path), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run([*git, 'init', '-q'], check=True)
    (path / 'a.txt').write_text('a')
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'init'], check=True)
    return path.resolve()


class HubBase(FlowBase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for target, value in (('agentforge.projects.registry_file', lambda: self.tmp / 'reg' / 'projects.json'),
                              ('agentforge.policy.load_global', lambda: Settings())):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.root = self.repo.resolve()
        self.gateway = NativeGateway(SimpleNamespace(agent=SimpleNamespace(settings=Settings(max_workers=2))))
        self.addCleanup(self.stop_hubs)
        self.consent(self.root)

    def stop_hubs(self):
        for hub in list(self.gateway.hubs.values()):
            hub.stop()
            if hub._thread:
                hub._thread.join(10)

    def consent(self, root, value=True, **policy):
        Settings(openrouter_consent=value, recovery={**self.POLICY, **policy}).save(root / '.agentforge' / 'settings.json')

    def call(self, session, name, **args):
        return self.gateway.call(session, 'codex', name, args)

    def bind(self, session, root=None):
        return self.call(session, 'agentforge_set_project', path=str(root or self.root))['run_id']

    def enqueue(self, session, key, **extra):
        return self.call(session, 'agentforge_enqueue', title=key, prompt=f'{key} work', **extra)['task_id']

    def hub(self, session):
        return self.gateway.sessions[session].hub

    def until(self, condition, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail('condition not reached')

    def status(self, hub, task):
        return hub.store.task(task)['status']

    def running(self, hub):
        return sum(t['status'] in ACTIVE for t in hub.store.tasks(100))


class SharedSchedulerTests(HubBase):
    def test_w12_two_sessions_share_one_scheduler_and_limit(self):
        self.plan({f'x{i}|*': ['idle'] for i in range(1, 5)})
        self.consent(self.root, idle_timeout=30, startup_timeout=30)
        run_a, run_b = self.bind(A), self.bind(B)
        self.assertNotEqual(run_a, run_b)
        self.assertEqual(len(self.gateway.hubs), 1)
        self.assertIs(self.hub(A), self.hub(B))
        hub = self.hub(A)
        a = [self.enqueue(A, 'x1'), self.enqueue(A, 'x2')]
        b = [self.enqueue(B, 'x3'), self.enqueue(B, 'x4')]
        self.assertEqual(self.call(A, 'agentforge_start')['queue'], 'running')
        self.assertEqual(self.call(B, 'agentforge_start')['queue'], 'running')
        self.until(lambda: self.running(hub) == 2)
        for _ in range(10):
            self.assertLessEqual(self.running(hub), 2)
            time.sleep(0.05)
        self.assertEqual({hub.store.task(i)['run_id'] for i in a}, {run_a})
        self.assertEqual({hub.store.task(i)['run_id'] for i in b}, {run_b})

        self.call(A, 'agentforge_stop')
        self.until(lambda: all(self.status(hub, i) == 'cancelled' for i in a))
        self.until(lambda: all(self.status(hub, i) in ACTIVE for i in b))
        self.assertLessEqual(self.running(hub), 2)
        with self.assertRaises(ValueError):
            self.call(A, 'agentforge_cancel_task', task_id=b[0])
        # a live task is only flagged by the call and turns cancelled once its worker is killed: wait, don't compare instantly
        self.assertIn(self.call(B, 'agentforge_cancel_task', task_id=b[0])['status'], (*ACTIVE, 'cancelled'))
        self.until(lambda: self.status(hub, b[0]) == 'cancelled')
        self.assertNotEqual(self.status(hub, b[1]), 'cancelled')

    def test_w12_pause_is_scoped_to_the_session(self):
        self.bind(A), self.bind(B)
        hub = self.hub(A)
        a, b = self.enqueue(A, 'p1'), self.enqueue(B, 'p2')
        self.call(A, 'agentforge_pause')
        self.call(B, 'agentforge_start')
        self.until(lambda: self.status(hub, b) == 'completed')
        time.sleep(0.6)
        self.assertEqual(self.status(hub, a), 'queued')
        self.call(A, 'agentforge_start')
        self.until(lambda: self.status(hub, a) == 'completed')

    def test_w12_close_drains_only_its_own_session_and_stops_with_the_last(self):
        self.plan({'d1|*': ['idle']})
        self.consent(self.root, idle_timeout=1.0, startup_timeout=30, backoff=[30], recovery_budget=100)
        run_a = self.bind(A)
        self.bind(B)
        hub = self.hub(A)
        self.call(A, 'agentforge_start')
        a, b = self.enqueue(A, 'ok1'), self.enqueue(B, 'd1')
        self.until(lambda: self.status(hub, a) == 'completed')
        self.until(lambda: self.status(hub, b) in ACTIVE)
        self.gateway.close(A)
        self.until(lambda: A not in self.gateway.sessions)
        self.assertIsNotNone(hub.store.run_detail(run_a)['ended_at'])
        self.assertIn(B, self.gateway.sessions)
        self.assertTrue(hub._thread.is_alive())
        self.assertNotIn(self.status(hub, b), ('cancelled', 'completed'))
        self.call(B, 'agentforge_stop')
        self.gateway.close(B)
        self.until(lambda: not self.gateway.sessions and not self.gateway.hubs)
        self.until(lambda: not hub._thread.is_alive())

    def test_w13_two_repos_run_simultaneously_with_separate_state(self):
        self.plan({'i1|*': ['idle'], 'i2|*': ['idle']})
        other = make_repo(self.tmp / 'other')
        self.consent(self.root, idle_timeout=30, startup_timeout=30)
        self.consent(other, idle_timeout=30, startup_timeout=30)
        self.bind(A), self.bind(C, other)
        h1, h2 = self.hub(A), self.hub(C)
        self.assertIsNot(h1, h2)
        self.assertEqual(set(self.gateway.hubs), {self.root, other})
        t1, t2 = self.enqueue(A, 'i1'), self.enqueue(C, 'i2')
        self.call(A, 'agentforge_start')
        self.call(C, 'agentforge_start')
        self.until(lambda: h1.store.task(t1)['worktree'] and h2.store.task(t2)['worktree'])
        self.until(lambda: self.status(h1, t1) in ACTIVE and self.status(h2, t2) in ACTIVE)
        self.assertEqual([t['id'] for t in h1.store.tasks(10)], [t1])
        self.assertEqual([t['id'] for t in h2.store.tasks(10)], [t2])
        self.assertNotEqual(h1.store.path, h2.store.path)
        self.assertTrue(Path(h1.store.task(t1)['worktree']).is_relative_to(self.root))
        self.assertTrue(Path(h2.store.task(t2)['worktree']).is_relative_to(other))
        self.call(A, 'agentforge_stop')
        self.until(lambda: self.status(h1, t1) == 'cancelled')
        self.assertIn(self.status(h2, t2), ACTIVE)
        self.assertEqual(set(projects.known()), {str(self.root), str(other)})


class IntegrationTests(HubBase):
    def test_integrated_requires_worktree_changes_in_the_working_tree(self):
        self.bind(A)
        hub = self.hub(A)
        task = self.enqueue(A, 'k')
        self.call(A, 'agentforge_start')
        self.until(lambda: self.status(hub, task) == 'completed')
        wt = Path(hub.store.task(task)['worktree'])
        (wt / 'out_k.txt').write_bytes(b'l1\nl2\n')
        (wt / 'a.txt').unlink()
        found = hub.store.acceptance(task)
        hub.store.record_acceptance(task, {**found, 'changed': sorted({*found['changed'], 'a.txt'})})
        result = self.call(A, 'agentforge_result', task_id=task)
        self.assertIn('out_k.txt', result['acceptance']['changed'] + result['acceptance']['untracked'])
        self.call(A, 'agentforge_review', task_id=task, accepted=True, rework=False)
        with self.assertRaisesRegex(ValueError, r'Not integrated yet.*(out_k\.txt.*a\.txt|a\.txt.*out_k\.txt)'):
            self.call(A, 'agentforge_integrated', task_id=task)
        self.assertIsNone(hub.store.task(task)['integrated_at'])

        (self.root / 'out_k.txt').write_bytes(b'l1\r\nl2\r\n')  # new file, CRLF differs from the worktree copy
        with self.assertRaisesRegex(ValueError, r'a\.txt') as caught:
            self.call(A, 'agentforge_integrated', task_id=task)
        self.assertNotIn('out_k.txt', str(caught.exception))
        (self.root / 'a.txt').unlink()  # deletion applied
        self.assertTrue(self.call(A, 'agentforge_integrated', task_id=task)['integrated'])
        row = hub.store.task(task)
        head = subprocess.run(['git', '-C', str(self.root), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        self.assertIsNotNone(row['integrated_at'])
        self.assertEqual(row['integrated_commit'], head)


class RecoveryTests(HubBase):
    def crashed(self, root, *, dangling=True):
        store = Store(root / '.agentforge' / 'state.sqlite3')
        run = store.begin_run('Native MCP session', 'codex')
        store.update_run(run, 'running')
        ids = {'run_running': store.add_task('r', 'p', run_id=run), 'run_queued': store.add_task('q', 'p', run_id=run)}
        store.update_task(ids['run_running'], status='running', force=True)
        if dangling:
            ids['lost'] = store.add_task('lost', 'p')
            store.update_task(ids['lost'], status='running', force=True)
            ids['waiting'] = store.add_task('waiting', 'p')
            store.update_task(ids['waiting'], status='retry_wait', force=True)
        return store, run, ids

    def test_w14_recover_all_after_simulated_crash(self):
        other = make_repo(self.tmp / 'other')
        self.consent(other, value=False)
        corrupt = self.tmp / 'corrupt'
        (corrupt / '.agentforge').mkdir(parents=True)
        (corrupt / '.git').mkdir()
        (corrupt / '.agentforge' / 'state.sqlite3').write_bytes(b'not a database' * 100)
        for path in (self.root, other, corrupt):
            projects.register(path)
        s1, run, ids1 = self.crashed(self.root)
        s2, _, ids2 = self.crashed(other)
        with patch('agentforge.orchestrator.launch_worker', side_effect=AssertionError('worker launched')) as launch:
            result = projects.recover_all(lambda: Settings())
        launch.assert_not_called()
        by = {Path(r['project']).name: r for r in result}
        self.assertEqual(len(result), 3)
        self.assertIn('error', by['corrupt'])
        self.assertEqual((by[self.root.name]['interrupted_runs'], by[self.root.name]['orphans']), (1, 1))
        for store, ids in ((s1, ids1), (s2, ids2)):
            self.assertEqual(store.task(ids['run_running'])['status'], 'cancelled')
            self.assertEqual(store.task(ids['run_queued'])['status'], 'cancelled')
            self.assertFalse([t for t in store.tasks(100) if t['status'] in ACTIVE])
        self.assertEqual(s1.run_detail(run)['state'], 'interrupted')
        self.assertEqual(s1.task(ids1['lost'])['status'], 'retry_wait')  # consent present: resumes later through the scheduler
        self.assertEqual(s1.task(ids1['waiting'])['status'], 'retry_wait')
        for key in ('lost', 'waiting'):
            row = s2.task(ids2[key])
            self.assertEqual(row['status'], 'recovery_exhausted')
            self.assertTrue(row['fallback_reason'].startswith('fatal: permission:'))
        self.assertEqual(by[other.name]['permission_exhausted'], 2)
        self.assertTrue(any(e['type'] == 'recovery.startup' for e in s1.events(limit=50)))
        self.assertEqual(projects.recover_all(lambda: Settings())[0]['interrupted_runs'], 0)  # idempotent

    def test_recovered_retry_wait_resumes_through_the_scheduler(self):
        store, _, ids = self.crashed(self.root)
        projects.register(self.root)
        projects.recover_all(lambda: Settings())
        self.bind(A)
        hub = self.hub(A)
        self.call(A, 'agentforge_start')
        self.until(lambda: self.status(hub, ids['lost']) == 'completed' and self.status(hub, ids['waiting']) == 'completed')


class RegistryTests(HubBase):
    def test_register_is_idempotent_atomic_and_tolerant(self):
        file = projects.registry_file()
        (self.tmp / '.git').mkdir()
        self.assertEqual(projects.known(), [])
        projects.register(self.root)
        projects.register(self.root)
        self.assertEqual(projects.known(), [str(self.root)])
        with patch('agentforge.projects.os.replace', side_effect=OSError('boom')), self.assertRaises(OSError):
            projects.register(self.tmp)
        self.assertEqual(json.loads(file.read_text()), [str(self.root)])
        self.assertEqual([p.name for p in file.parent.iterdir()], ['projects.json'])
        file.write_text('{broken')
        self.assertEqual(projects.known(), [])
        file.write_text(json.dumps([str(self.root), 5, None]))
        self.assertEqual(projects.known(), [str(self.root)])
        projects.register(self.tmp)
        self.assertEqual(projects.known(), [str(self.root), str(self.tmp.resolve())])

    def test_known_prunes_dead_entries_and_caps_the_registry(self):
        file = projects.registry_file()
        file.parent.mkdir(parents=True, exist_ok=True)
        gone, plain = self.tmp / 'gone', self.tmp / 'plain'
        plain.mkdir()
        file.write_text(json.dumps([str(gone), str(plain), str(self.root)]))
        self.assertEqual(projects.known(), [str(self.root)])
        self.assertEqual(json.loads(file.read_text()), [str(self.root)])
        repos = []
        for i in range(projects.MAX_PROJECTS + 5):
            repo = self.tmp / f'r{i}'
            (repo / '.git').mkdir(parents=True)
            repos.append(str(repo))
        file.write_text(json.dumps(repos))
        self.assertEqual(projects.known(), repos[-projects.MAX_PROJECTS:])
        extra = self.tmp / 'extra'
        (extra / '.git').mkdir(parents=True)
        projects.register(extra)
        self.assertEqual(len(projects.known()), projects.MAX_PROJECTS)
        self.assertEqual(projects.known()[-1], str(extra.resolve()))

    def test_set_project_registers_in_every_entrypoint(self):
        self.bind(A)
        self.assertEqual(projects.known(), [str(self.root)])
        from agentforge.runtime import set_project
        with patch.dict(os.environ, {'AGENTFORGE_HOME': str(self.tmp / 'home')}):
            os.environ.pop('AGENTFORGE_PROJECT', None)
            other = make_repo(self.tmp / 'other')
            set_project(other)
        self.assertIn(str(other), projects.known())


if __name__ == '__main__':
    unittest.main()
