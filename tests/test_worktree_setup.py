import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from agentforge.orchestrator import AgentForge


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True).stdout.strip()


class WorktreeSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
        self.forge = AgentForge(self.repo)
        self.base = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def test_concurrent_creation_never_reports_escape(self):
        def make(i):
            self.forge._create_worktree(f"t{i}", self.forge.worktrees / f"t{i}", self.base)
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(make, range(40)))
        self.assertEqual(len(list(self.forge.worktrees.iterdir())), 40)

    def test_case_and_slash_variants_are_inside(self):
        wt = Path(str(self.forge.worktrees).swapcase()) / "x" if Path(str(self.repo).swapcase()).exists() else self.forge.worktrees / "x"
        self.forge._create_worktree("x", wt, self.base)

    def test_real_escape_is_rejected_after_retry(self):
        with mock.patch("agentforge.orchestrator.time.sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "escaped"):
                self.forge._create_worktree("e", self.repo.parent / "outside", self.base)
        sleep.assert_called_once()

    def test_transient_failure_is_retried_once(self):
        real = subprocess.run
        calls = []
        def flaky(cmd, *a, **k):
            if "worktree" in cmd and not calls:
                calls.append(1)
                return subprocess.CompletedProcess(cmd, 1, "", "transient")
            return real(cmd, *a, **k)
        with mock.patch("agentforge.orchestrator.subprocess.run", flaky), mock.patch("agentforge.orchestrator.time.sleep"):
            self.forge._create_worktree("r", self.forge.worktrees / "r", self.base)
        self.assertTrue((self.forge.worktrees / "r").is_dir())


if __name__ == "__main__":
    unittest.main()
