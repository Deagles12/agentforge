import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from agentforge.cleanup import find_orphans, remove_orphans
from agentforge.orchestrator import AgentForge


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True).stdout.strip()


class CleanupTests(unittest.TestCase):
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

    def make(self, name):
        wt = self.forge.worktrees / name
        self.forge._create_worktree(name, wt, self.base)
        return wt

    def classify(self, *tasks, **kw):
        found = find_orphans(self.repo, list(tasks), **kw)
        return {e["name"] for e in found["remove"]}, {e["name"]: e["reason"] for e in found["keep"]}

    def test_integrated_clean_removed(self):
        wt = self.make("t1")
        remove, _ = self.classify({"id": "t1", "status": "completed", "integrated_at": 1.0})
        self.assertEqual(remove, {"t1"})
        found = find_orphans(self.repo, [{"id": "t1", "status": "completed", "integrated_at": 1.0}])
        remove_orphans(self.repo, found["remove"], dry_run=False)
        self.assertFalse(wt.exists())
        self.assertEqual(git(self.repo, "branch", "--list", "agentforge/t1"), "")

    def test_dry_run_removes_nothing(self):
        wt = self.make("t1")
        out = self.forge.cleanup_worktrees()
        self.assertTrue(out["dry_run"])
        self.assertTrue(wt.exists())
        self.assertIn("agentforge/t1", git(self.repo, "branch", "--list", "agentforge/t1"))

    def test_dirty_kept(self):
        wt = self.make("t1")
        (wt / "new.txt").write_text("x")
        remove, keep = self.classify({"id": "t1", "status": "completed", "integrated_at": 1.0})
        self.assertEqual(remove, set())
        self.assertIn("untracked", keep["t1"])

    def test_awaiting_review_and_live_kept(self):
        self.make("t1"); self.make("t2"); self.make("t3-a2")
        remove, keep = self.classify({"id": "t1", "status": "completed", "integrated_at": None, "reviewed": 0},
                                     {"id": "t2", "status": "running"}, {"id": "t3", "status": "starting"})
        self.assertEqual(remove, set())
        self.assertEqual(set(keep), {"t1", "t2", "t3-a2"})

    def test_failed_needs_review_or_age(self):
        self.make("t1"); self.make("t2"); self.make("t3")
        now = time.time()
        remove, keep = self.classify({"id": "t1", "status": "failed", "ended_at": now},
                                     {"id": "t2", "status": "failed", "ended_at": now - 15 * 86400},
                                     {"id": "t3", "status": "failed", "reviewed": 1, "ended_at": now}, now=now)
        self.assertEqual((remove, set(keep)), ({"t2", "t3"}, {"t1"}))

    def test_unknown_worktree_kept(self):
        self.make("ghost")
        remove, keep = self.classify()
        self.assertEqual((remove, set(keep)), (set(), {"ghost"}))


if __name__ == "__main__":
    unittest.main()
