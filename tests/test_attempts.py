import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from agentforge.db import Store


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'db.sqlite'
        self.store = Store(self.path)

    def started(self, **kw):
        task = self.store.add_task('t', 'p', **kw)
        return task, self.store.begin_attempt(task, 'm1')

    def test_migration_keeps_old_rows(self):
        old = Path(self.tmp.name) / 'old.sqlite'
        db = sqlite3.connect(old)
        with db:
            db.execute("""CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued', model TEXT, worktree TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                error TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, created REAL NOT NULL, updated REAL NOT NULL)""")
            db.execute("INSERT INTO tasks(id,title,prompt,attempts,created,updated) VALUES('a','T','P',2,1,1)")
        db.close()
        task = Store(old).task('a')
        self.assertEqual((task['title'], task['owner'], task['generation'], task['task_kind']),
                         ('T', 'worker', 0, 'code_change'))
        self.assertEqual(task['attempts'], [])
        with Store(old).connect() as db:
            self.assertEqual(db.execute("SELECT attempts FROM tasks WHERE id='a'").fetchone()[0], 2)

    def test_begin_and_finish(self):
        task, a = self.started()
        self.assertEqual((a['number'], a['generation']), (1, 1))
        self.assertTrue(self.store.heartbeat(a['attempt_id'], 1))
        self.assertTrue(self.store.finish_attempt(a['attempt_id'], 1, exit_code=1, category='rate_limit', error='429', usage={'x': 1}))
        row = self.store.attempts(task)[0]
        self.assertEqual((row['category'], row['usage'], row['exit_code']), ('rate_limit', {'x': 1}, 1))
        self.assertIsNotNone(row['ended_at'])
        self.assertEqual(len(self.store.task(task)['attempts']), 1)
        self.assertTrue(any(e['type'] == 'attempt.started' for e in self.store.events(task_id=task)))

    def test_stale_generation(self):
        task, a = self.started()
        b = self.store.begin_attempt(task, 'm2')
        self.assertEqual(b['generation'], 2)
        self.assertFalse(self.store.heartbeat(a['attempt_id'], 1))
        self.assertFalse(self.store.finish_attempt(a['attempt_id'], 1, exit_code=0))
        self.assertFalse(self.store.update_task(task, generation=1, status='completed'))
        self.assertFalse(self.store.mark_recovery_exhausted(task, 1, 'x'))
        self.assertFalse(self.store.mark_retry_wait(task, 1, next_retry_at=1, category='c', error='e'))
        self.assertEqual(self.store.task(task)['status'], 'starting')
        self.assertTrue(self.store.update_task(task, generation=2, status='running'))

    def test_retry_wait_counts_as_slot(self):
        task, a = self.started()
        self.assertTrue(self.store.mark_retry_wait(task, 1, next_retry_at=time.time() + 60, category='c', error='e'))
        self.store.add_task('t2', 'p')
        self.assertEqual(self.store.claim_ready_tasks(1), [])
        self.assertEqual(len(self.store.claim_ready_tasks(2)), 1)

    def test_recovery_started_preserved(self):
        task, a = self.started()
        self.store.mark_retry_wait(task, 1, next_retry_at=5, category='c', error='e', recovery_started_at=100.0)
        b = self.store.begin_attempt(task, 'm1')
        self.store.mark_retry_wait(task, 2, next_retry_at=9, category='c', error='e2', recovery_started_at=200.0)
        row = Store(self.path).task(task)
        self.assertEqual((row['recovery_started_at'], row['next_retry_at'], row['error']), (100.0, 9, 'e2'))
        self.assertEqual(len(row['attempts']), 2)

    def test_cancel_in_retry_wait(self):
        task, a = self.started()
        self.store.mark_retry_wait(task, 1, next_retry_at=5, category='c', error='e')
        self.assertEqual(self.store.request_cancel(task), 'cancelled')
        self.assertFalse(self.store.update_task(task, status='running'))
        row = self.store.task(task)
        self.assertEqual((row['status'], row['cancel_requested'], row['owner'], row['next_retry_at']), ('cancelled', 1, 'worker', None))
        self.assertTrue(self.store.update_task(task, status='running', force=True))

    def test_cancel_running_only_flags(self):
        task, a = self.started()
        self.assertEqual(self.store.request_cancel(task), 'starting')
        self.assertEqual(self.store.task(task)['cancel_requested'], 1)

    def test_recovery_exhausted_and_dependents(self):
        task, a = self.started()
        child = self.store.add_task('c', 'p', depends_on=[task])
        grandchild = self.store.add_task('g', 'p', depends_on=[child])
        self.assertTrue(self.store.mark_recovery_exhausted(task, 1, 'budget', 'rate_limit'))
        self.assertTrue(self.store.mark_recovery_exhausted(task, 1, 'budget'))
        row = self.store.task(task)
        self.assertEqual((row['status'], row['owner'], row['fallback_reason'], row['error_category']),
                         ('recovery_exhausted', 'coordinator', 'budget', 'rate_limit'))
        self.assertIsNotNone(row['ended_at'])
        self.assertEqual(self.store.claim_ready_tasks(3), [])
        self.assertEqual(self.store.task(child)['error'], f'Dependency {task} recovery_exhausted')
        self.assertEqual(self.store.task(child)['status'], 'blocked')
        self.assertEqual(self.store.task(grandchild)['status'], 'blocked')
        self.assertEqual({t['status'] for t in self.store.tasks(state='failed')}, {'recovery_exhausted', 'blocked'})

    def test_idempotency_key(self):
        one = self.store.add_task('t', 'p', run_id='r', idempotency_key='k')
        self.assertEqual(self.store.add_task('t', 'p', run_id='r', idempotency_key='k'), one)
        self.assertNotEqual(self.store.add_task('t', 'p', run_id='r2', idempotency_key='k'), one)

    def test_retry_from_exhausted(self):
        task, a = self.started()
        self.store.mark_recovery_exhausted(task, 1, 'x')
        new = self.store.change_task(task, 'retry')
        self.assertNotEqual(new, task)
        self.assertEqual(self.store.task(new)['status'], 'queued')

    def test_recover_runs_closes_attempts(self):
        run = self.store.begin_run('p')
        task = self.store.add_task('t', 'p', run_id=run)
        a = self.store.begin_attempt(task, 'm')
        self.store.recover_runs()
        self.assertEqual(self.store.attempts(task)[0]['error'], 'Session interrupted')
        self.assertEqual(self.store.task(task)['status'], 'cancelled')

    def test_orphaned_attempts(self):
        task, a = self.started()
        self.assertEqual([t['id'] for t in self.store.orphaned_attempts()], [task])


if __name__ == '__main__':
    unittest.main()
