import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentforge import cli
from agentforge.db import Store
from agentforge.orchestrator import AgentForge


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True).stdout.strip()


class CleanupCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'i')
        forge = AgentForge(self.repo, Store(self.repo / '.agentforge' / 'state.sqlite3'))
        base = git(self.repo, 'rev-parse', 'HEAD')
        self.done = forge.store.add_task('done', 'x')
        self.live = forge.store.add_task('live', 'x')
        forge.store.update_task(self.done, status='cancelled')
        forge.store.update_task(self.live, status='running')
        for name in (self.done, self.live, 'stray'):
            forge._create_worktree(name, forge.worktrees / name, base)

    def run_cli(self, *args):
        out = io.StringIO()
        with patch.object(sys, 'argv', ['agentforge', 'cleanup-worktrees', str(self.repo), *args]), \
                patch('agentforge.cli.service', wraps=cli.service) as service, contextlib.redirect_stdout(out):
            cli.main()
        return out.getvalue(), service

    def branches(self):
        return git(self.repo, 'branch', '--list', 'agentforge/*')

    def test_default_is_dry_run_and_explains_keeps(self):
        text, _ = self.run_cli()
        self.assertIn('dry run', text)
        self.assertIn(self.done, text)
        self.assertIn('live attempt', text)
        self.assertIn('no matching task', text)
        self.assertEqual(self.branches().count('agentforge/'), 3)

    def test_apply_removes_only_finished_clean_worktrees(self):
        text, _ = self.run_cli('--apply')
        self.assertIn('Removal results (1)', text)
        branches = self.branches()
        self.assertNotIn(self.done, branches)
        self.assertIn(self.live, branches)
        self.assertIn('stray', branches)


if __name__ == '__main__':
    unittest.main()
