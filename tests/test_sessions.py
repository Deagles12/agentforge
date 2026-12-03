import tempfile
import unittest
import sqlite3
import sys
import subprocess
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agentforge.db import Store
from agentforge.process_tree import ProcessTree, WorkspaceLock
from agentforge.orchestrator import AgentForge, launch_worker
from agentforge.providers import Model
from agentforge.workspace import prepare_workspace


class SessionTests(unittest.TestCase):
    def test_events_and_run_identity_survive_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            store = Store(path)
            run = store.begin_run('Build a fixture')
            task = store.add_task('Fixture', 'Build it', run_id=run)
            store.log(task, 'INFO', 'Working')
            reopened = Store(path)
            self.assertEqual(reopened.runs()[0]['id'], run)
            events = reopened.events(after=0)
            self.assertTrue(any(row['task_id'] == task and row['run_id'] == run for row in events))
            self.assertEqual(reopened.events(after=events[-1]['id']), [])

    def test_migration_preserves_existing_tasks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('''CREATE TABLE tasks(id TEXT PRIMARY KEY,title TEXT,prompt TEXT,status TEXT,
                    model TEXT,worktree TEXT,attempts INTEGER,error TEXT,input_tokens INTEGER,
                    output_tokens INTEGER,cost_usd REAL,created REAL,updated REAL)''')
                db.execute("INSERT INTO tasks(id,title,prompt,status,created,updated) VALUES('old','Legacy','Keep','completed',1,1)")
            task = Store(path).task('old')
            self.assertEqual(task['status'],'completed')
            self.assertIsNone(task['run_id'])

    def test_recovery_is_scoped_and_retry_retains_previous_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 'state.sqlite3')
            legacy = store.add_task('Legacy','Keep queued')
            run = store.begin_run('Interrupted')
            task = store.add_task('Fixture','Build it',run_id=run)
            store.update_task(task,status='testing')
            store.recover_runs()
            self.assertEqual(store.runs()[0]['state'],'interrupted')
            self.assertEqual(store.task(task)['status'],'cancelled')
            self.assertEqual(store.task(legacy)['status'],'queued')
            retry = store.change_task(task,'retry')
            self.assertNotEqual(retry,task)
            self.assertEqual(store.task(retry)['status'],'queued')
            self.assertEqual(store.claim_ready_tasks(3,run),[])
            store.set_control('queue','running')
            self.assertEqual(store.claim_ready_tasks(3,run)[0]['id'],retry)
            self.assertEqual(store.task(legacy)['status'],'queued')

    def test_workspace_lock_releases_and_rejects_second_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder)/'lease.lock'
            with WorkspaceLock(lock):
                with self.assertRaises(RuntimeError):
                    with WorkspaceLock(lock):
                        self.fail('Two simultaneous owners')
            with WorkspaceLock(lock):
                pass

    def test_mixed_task_pagination_and_agent_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            for index in range(65):
                store.add_task(f'ПЕРЕВІРКА {index}','Fixture')
            first = store.tasks(30,0,query='перевірка')
            second = store.tasks(30,30,query='перевірка')
            self.assertEqual(len(first),30)
            self.assertFalse({row['id'] for row in first} & {row['id'] for row in second})
            for maximum, expected in ((1,1),(3,2),(5,2)):
                self.assertEqual(len(store.claim_ready_tasks(maximum)),expected)
                self.assertEqual(len(store.dashboard_state(0)[1]),maximum)

    def test_integration_requires_actual_accepted_review(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            run = store.begin_run('Integration')
            task = store.add_task('Fixture','Check',run_id=run)
            store.update_task(task,status='completed')
            with self.assertRaises(ValueError):
                store.record_integration(task)
            store.record_review(task,accepted=True,rework=False)
            store.record_integration(task)
            store.record_integration(task)
            self.assertEqual(store.run_stages(run)['integrated'],1)
            events = store.events(run_id=run)
            self.assertEqual(sum(event['type']=='task.integrated' for event in events),1)

    def test_process_tree_stops_descendant_holding_stdout(self):
        tree = ProcessTree()
        script = ('import subprocess,sys,time; '
                  'subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); '
                  'print("ready",flush=True); time.sleep(30)')
        proc = tree.launch([sys.executable,'-c',script],stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(),'ready')
            tree.close()
            proc.communicate(timeout=5)
        finally:
            tree.close()

    def test_worker_fixture_runs_in_separate_git_worktree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = prepare_workspace(Path(folder))
            agent = AgentForge(root)
            agent.openrouter_only = True
            agent.run_id = agent.store.begin_run('Isolated smoke')
            task_id = agent.store.add_task('Fixture','Write worker.txt',run_id=agent.run_id)
            run_command = subprocess.run

            def cli_help(command, *args, **kwargs):
                if command[:3] == [sys.executable,'run','--help']:
                    command = [sys.executable,'--help']
                return run_command(command,*args,**kwargs)

            def fixture(command, cwd, env):
                self.assertIn('openrouter/fixture:free',command)
                script = ('from pathlib import Path; Path("worker.txt").write_text("ok"); '
                          'print(\'{"type":"step_finish","part":{"cost":0,"tokens":{"input":4,"output":2}}}\')')
                return launch_worker([sys.executable,'-c',script],cwd,env)

            with patch('agentforge.orchestrator.resolve_opencode',return_value=sys.executable), \
                 patch('agentforge.orchestrator.subprocess.run',side_effect=cli_help), \
                 patch('agentforge.orchestrator.discover_models',return_value=([Model('openrouter','openrouter/fixture:free',True)],None)), \
                 patch('agentforge.orchestrator.launch_worker',side_effect=fixture), \
                 patch('agentforge.orchestrator.read_key',return_value=None):
                agent.start()
                try:
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        task = agent.store.task(task_id)
                        if task['status'] in ('completed','failed'):
                            break
                        time.sleep(.08)
                    self.assertEqual(task['status'],'completed',task['error'])
                    self.assertEqual((Path(task['worktree'])/'worker.txt').read_text(),'ok')
                    self.assertFalse((root/'worker.txt').exists())
                    self.assertEqual(task['input_tokens'],4)
                    self.assertEqual(task['output_tokens'],2)
                    self.assertEqual(task['cost_usd'],0)
                    self.assertIsNone(task['cached_input_tokens'])
                finally:
                    agent.stop()
                    agent._thread.join(5)
