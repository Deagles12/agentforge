import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge import native, orchestrator, policy
from agentforge.config import Settings
from agentforge.db import Store
from agentforge.mcp_server import TOOLS, Server
from agentforge.orchestrator import AgentForge
from agentforge.runtime import service
from tests.test_policy_entrypoints import PolicyBase
from tests.test_recovery_flow import M1, M2, MODELS, FlowBase


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                          capture_output=True, text=True, check=True).stdout


class SchedulerTests(FlowBase):
    def test_restart_on_same_agent_resumes_retry_wait(self):
        self.plan({'t|*': ['fail', 'ok']})
        agent = self.agent(policy={'backoff': [1.0], 'recovery_budget': 6})
        task = agent.enqueue('t', 't work')
        agent.start()
        self.wait_for(agent, [task], states={'retry_wait'})
        agent.stop()
        agent._thread.join(10)
        self.assertEqual(agent._running, set())
        agent.start()
        self.wait_for(agent, [task])
        self.assertEqual(agent.store.task(task)['status'], 'completed')
        self.assertEqual(len(self.launches()), 2)

    def orphan(self, agent, key='t', run_id=None):
        task = agent.enqueue(key, f'{key} work')
        agent.store.claim_ready_tasks(3)
        agent.store.begin_attempt(task, M1, worktree=str(self.repo / 'gone'), base_commit=git(self.repo, 'rev-parse', 'HEAD').strip())
        agent.store.update_task(task, status='running')
        return task

    def test_orphaned_running_task_is_resumed_within_budget(self):
        agent = self.agent()
        task = self.orphan(agent)
        agent.start()
        self.wait_for(agent, [task])
        row = agent.store.task(task)
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(len(row['attempts']), 2)
        first = row['attempts'][0]
        self.assertEqual((first['error'], first['category']), ('worker process lost', 'transient'))
        self.assertIsNotNone(first['ended_at'])
        self.assertEqual(len(self.launches()), 1)

    def test_orphan_with_spent_attempts_goes_to_recovery_exhausted(self):
        agent = self.agent(policy={'max_attempts': 1})
        task = self.orphan(agent)
        agent.start()
        self.wait_for(agent, [task])
        row = agent.store.task(task)
        self.assertEqual((row['status'], row['owner']), ('recovery_exhausted', 'coordinator'))
        self.assertEqual(self.launches(), [])

    def test_orphan_of_another_run_is_left_alone(self):
        agent = self.agent()
        task = self.orphan(agent)
        agent.run_id = 'other-run'
        agent.start()
        time.sleep(0.5)
        self.assertEqual(agent.store.task(task)['status'], 'running')


class ClassificationTests(FlowBase):
    def test_tool_and_text_output_does_not_classify_failure(self):
        self.plan({'t|*': ['tooltext', 'ok']})
        agent, _, row = self.run_one('t')
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(row['attempts'][0]['category'], 'transient')
        self.assertEqual(self.models(row), [M1, M1])
        self.assertEqual(agent.cooldowns.snapshot(), {})

    def test_exit_zero_with_auth_error_event_is_auth(self):
        self.plan({'t|*': ['err401']})
        _, _, row = self.run_one('t')
        self.assertEqual((row['status'], row['error_category']), ('recovery_exhausted', 'auth'))
        self.assertEqual(len(row['attempts']), 1)

    def test_exit_zero_with_rate_limit_error_event_switches_model(self):
        self.plan({f't|{M1}': ['err429']})
        agent, _, row = self.run_one('t')
        self.assertEqual(row['status'], 'completed')
        self.assertEqual(row['attempts'][0]['category'], 'model_rate_limit')
        self.assertEqual(self.models(row), [M1, M2])
        self.assertTrue(agent.cooldowns.is_open(f'model:{M1}'))


class ResultKindTests(FlowBase):
    def test_commit_in_worktree_counts_as_change(self):
        self.plan({'t|*': ['commit']})
        _, _, row = self.run_one('t')
        self.assertEqual((row['status'], len(row['attempts'])), ('completed', 1))

    def test_non_code_kind_may_finish_without_changes(self):
        self.plan({'t|*': ['nochange']})
        agent = self.agent()
        task = agent.enqueue('t', 't work', task_kind='research')
        agent.start()
        self.wait_for(agent, [task])
        row = agent.store.task(task)
        self.assertEqual((row['status'], row['task_kind']), ('completed', 'research'))

    def test_task_kind_is_validated_and_copied_on_retry(self):
        agent = self.agent()
        with self.assertRaisesRegex(ValueError, 'task_kind'):
            agent.enqueue('t', 'p', task_kind='bogus')
        task = agent.enqueue('t', 'p', task_kind='review')
        agent.store.update_task(task, status='failed')
        new = agent.store.change_task(task, 'retry')
        self.assertEqual(agent.store.task(new)['task_kind'], 'review')

    def test_mcp_enqueue_exposes_and_forwards_task_kind(self):
        props = next(t for t in TOOLS if t['name'] == 'agentforge_enqueue')['inputSchema']['properties']
        self.assertEqual(props['task_kind']['enum'], ['code_change', 'research', 'review', 'test', 'command'])
        agent = self.agent()
        server = Server()
        server.agent = agent
        with patch.object(Server, '_allow'):
            task = server.call('agentforge_enqueue', {'title': 't', 'prompt': 'p', 'task_kind': 'command'})['task_id']
            self.assertEqual(agent.store.task(task)['task_kind'], 'command')
            for key in ('k' * 129, '', 5):
                with self.assertRaisesRegex(ValueError, 'idempotency_key'):
                    server.call('agentforge_enqueue', {'title': 't', 'prompt': 'p', 'idempotency_key': key})


class CancelDuringTestingTests(FlowBase):
    def test_cancel_while_testing_is_cancelled_not_validation_failed(self):
        (self.repo / 'slow_check.py').write_text(
            'import time, unittest\nclass T(unittest.TestCase):\n    def test_slow(self):\n        time.sleep(30)\n')
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', 'slow')
        agent = self.agent()
        task = agent.enqueue('t', 't work', tests=['slow_check'])
        agent.start()
        self.wait_for(agent, [task], states={'testing'})
        time.sleep(0.5)
        agent.cancel_task(task)
        self.wait_for(agent, [task], timeout=20)
        row = agent.store.task(task)
        self.assertEqual(row['status'], 'cancelled')
        self.assertNotEqual(row['validation_status'], 'failed')


class SetupRetryTests(FlowBase):
    def probe(self, errors):
        calls = []

        def probe(_self):
            calls.append(1)
            if len(calls) <= errors:
                raise RuntimeError('discovery hiccup')
            return sys.executable, [], MODELS
        return calls, probe

    def test_transient_probe_error_is_retried(self):
        calls, probe = self.probe(2)
        with patch.object(AgentForge, '_probe', probe), patch.object(orchestrator, 'SETUP_RETRY_DELAY', (0.01, 0.02)):
            _, _, row = self.run_one('t')
        self.assertEqual((row['status'], len(calls)), ('completed', 3))

    def test_persistent_probe_error_is_fatal_after_three_tries(self):
        calls, probe = self.probe(99)
        with patch.object(AgentForge, '_probe', probe), patch.object(orchestrator, 'SETUP_RETRY_DELAY', (0.01, 0.02)):
            _, _, row = self.run_one('t')
        self.assertEqual((row['status'], row['error_category'], len(calls)), ('recovery_exhausted', 'config_fatal', 3))

    def test_missing_executable_is_not_retried(self):
        calls = []

        def probe(_self):
            calls.append(1)
            raise FileNotFoundError('opencode')
        with patch.object(AgentForge, '_probe', probe):
            _, _, row = self.run_one('t')
        self.assertEqual((row['status'], len(calls)), ('recovery_exhausted', 1))


class TempRepo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'repo'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        (self.root / 'a.txt').write_text('a\n')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'init')
        self.global_dir = Path(tmp.name) / 'global'
        patcher = patch.object(policy, 'default_path', lambda: self.global_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_global(self, **fields):
        Settings(**fields).save(self.global_dir / '.agentforge' / 'settings.json')

    def write_project(self, value=True):
        Settings(openrouter_consent=value).save(self.root / '.agentforge' / 'settings.json')


class PolicyFileTests(TempRepo):
    def test_global_settings_are_the_dashboard_workspace_file(self):
        self.write_global(native_mode='direct')
        self.write_project()
        self.assertEqual(policy.load_global().native_mode, 'direct')
        self.assertIn('Direct mode', policy.delegation_denied(self.root))
        self.write_global(openrouter_consent=False)
        self.assertIn('global settings', policy.delegation_denied(self.root))

    def test_service_enforces_consent_on_every_attempt(self):
        agent = service(self.root)
        self.assertIn('project-consent', agent.delegation_check())
        self.write_project()
        self.assertIsNone(agent.delegation_check())
        self.write_global(native_mode='direct')
        self.assertIn('Direct mode', agent.delegation_check())

    def test_dashboard_settings_save_writes_explicit_consent_key(self):
        Settings(max_workers=2).save(self.root / '.agentforge' / 'settings.json')
        self.assertIsNone(policy.delegation_denied(self.root))

    def test_unreadable_settings_are_retried_then_denied(self):
        path = self.root / '.agentforge' / 'settings.json'
        path.parent.mkdir()
        path.write_text('{broken', encoding='utf-8')
        with patch.object(policy.time, 'sleep') as sleep:
            self.assertIn('project-consent', policy.delegation_denied(self.root))
        self.assertEqual(sleep.call_count, 2)

    def test_transient_read_error_does_not_deny(self):
        path = self.root / '.agentforge' / 'settings.json'
        path.parent.mkdir()
        path.write_text('{broken', encoding='utf-8')
        with patch.object(policy.time, 'sleep', side_effect=lambda _: self.write_project()):
            self.assertIsNone(policy.delegation_denied(self.root))

    def test_missing_file_is_denied_without_retrying(self):
        with patch.object(policy.time, 'sleep') as sleep:
            self.assertIn('project-consent', policy.delegation_denied(self.root))
        sleep.assert_not_called()

    def test_settings_save_is_atomic(self):
        path = self.root / 'cfg' / 'settings.json'
        Settings(max_workers=2).save(path)
        with patch('agentforge.config.os.replace', side_effect=OSError('boom')), self.assertRaises(OSError):
            Settings(max_workers=4).save(path)
        self.assertEqual(Settings.load(path).max_workers, 2)
        self.assertEqual([p.name for p in path.parent.iterdir()], ['settings.json'])


class IdempotencyTests(unittest.TestCase):
    def test_dead_task_is_replaced_but_live_or_completed_is_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 's.sqlite3')
            one = store.add_task('t', 'p', run_id='r', idempotency_key='k')
            self.assertEqual(store.add_task('t', 'p', run_id='r', idempotency_key='k'), one)
            store.update_task(one, status='completed')
            self.assertEqual(store.add_task('t', 'p', run_id='r', idempotency_key='k'), one)
            for dead in ('failed', 'recovery_exhausted', 'cancelled', 'blocked'):
                store.update_task(one, status=dead, force=True)
                two = store.add_task('t', 'p', run_id='r', idempotency_key='k')
                self.assertNotEqual(two, one)
                self.assertEqual(store.add_task('t', 'p', run_id='r', idempotency_key='k'), two)
                store.update_task(two, status='completed')
                one = two


class WorktreeDiffTests(PolicyBase):
    def test_diff_leaves_live_index_untouched(self):
        wt = self.root / '.agentforge' / 'wt-diff'
        git(self.root, 'worktree', 'add', '-b', 'w', str(wt))
        (wt / 'a.txt').write_text('changed\n')
        (wt / 'new.txt').write_text('new\n')
        index = Path(git(wt, 'rev-parse', '--git-path', 'index').strip())
        index = index if index.is_absolute() else wt / index
        before = index.read_bytes()
        text, files, total = native.worktree_diff(wt, 'HEAD')
        self.assertIn('new.txt', text)
        self.assertIn('+changed', text)
        self.assertEqual(index.read_bytes(), before)
        self.assertIn('?? new.txt', git(wt, 'status', '--short'))
        self.assertIn('new.txt', files)

    def test_git_failure_returns_error_instead_of_raising(self):
        self.consent()
        self.bind()
        task = self.enqueue()
        folder = self.agent.worktrees / 'w'
        folder.mkdir(parents=True)
        self.agent.store.update_task(task, worktree=str(folder))
        with patch.object(native, 'worktree_diff', side_effect=subprocess.TimeoutExpired('git', 10)):
            result = self.call('agentforge_result', task_id=task)
        self.assertIn('error', result)
        self.assertEqual(result['task']['id'], task)


if __name__ == '__main__':
    unittest.main()
