import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentforge import projects
from agentforge.config import Settings
from agentforge.db import Store
from agentforge.process_tree import WorkspaceLock

HOLDER = ("import sys,time;from pathlib import Path;from agentforge.process_tree import WorkspaceLock\n"
          "l=WorkspaceLock(Path(sys.argv[1]));l.__enter__();print('held',flush=True);sys.stdin.readline()")


class RecoveryLeaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root / '.agentforge' / 'state.sqlite3')
        self.run = self.store.begin_run('live', 'codex')
        self.store.update_run(self.run, 'running')
        self.task = self.store.add_task('t', 'p', run_id=self.run)
        self.store.update_task(self.task, status='running', force=True)
        self.lock = self.root / '.agentforge' / 'scheduler.lock'

    def test_live_owner_is_skipped_untouched_then_recovered_after_release(self):
        with WorkspaceLock(self.lock):
            result = projects.recover_project(self.root, Settings())
            self.assertEqual(result, {'project': str(self.root), 'skipped': 'owner alive'})
            self.assertEqual(self.store.run_detail(self.run)['state'], 'running')
            self.assertEqual(self.store.task(self.task)['status'], 'running')
        result = projects.recover_project(self.root, Settings())
        self.assertEqual(result['interrupted_runs'], 1)
        self.assertEqual(self.store.run_detail(self.run)['state'], 'interrupted')
        self.assertEqual(self.store.task(self.task)['status'], 'cancelled')
        with WorkspaceLock(self.lock):  # recovery released the lease
            pass

    def test_lock_held_by_another_process(self):
        proc = subprocess.Popen([sys.executable, '-c', HOLDER, str(self.lock)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parent.parent)
        try:
            self.assertEqual(proc.stdout.readline().strip(), 'held')
            self.assertEqual(projects.recover_project(self.root, Settings())['skipped'], 'owner alive')
            self.assertEqual(self.store.run_detail(self.run)['state'], 'running')
        finally:
            proc.stdin.write('\n')
            proc.stdin.close()
            proc.wait(10)
            proc.stdout.close()
        self.assertEqual(projects.recover_project(self.root, Settings())['interrupted_runs'], 1)

    def test_recover_all_reports_skip_and_keeps_going(self):
        other = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__('shutil').rmtree(other, ignore_errors=True))
        s2 = Store(other / '.agentforge' / 'state.sqlite3')
        run2 = s2.begin_run('x', 'codex')
        s2.update_run(run2, 'running')
        from unittest.mock import patch
        with patch.object(projects, 'known', lambda: [str(self.root), str(other)]), WorkspaceLock(self.lock):
            by = {Path(r['project']).resolve(): r for r in projects.recover_all(lambda: Settings())}
        self.assertEqual(by[self.root]['skipped'], 'owner alive')
        self.assertEqual(by[other]['interrupted_runs'], 1)
        self.assertEqual(self.store.run_detail(self.run)['state'], 'running')


if __name__ == '__main__':
    unittest.main()
