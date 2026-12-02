import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agentforge.workspace import prepare_workspace


@unittest.skipUnless(shutil.which("git"), "Git required")
class WorkspaceTests(unittest.TestCase):
    def test_workspace_is_nested_and_existing_files_are_not_committed(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            subprocess.run(["git", "init", str(parent)], check=True, capture_output=True)
            root = parent / "workspace"
            root.mkdir()
            (root / "existing.txt").write_text("keep", encoding="utf-8")
            self.assertEqual(prepare_workspace(root), root)
            self.assertEqual(prepare_workspace(root), root)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
            self.assertEqual(git("rev-list", "--count", "HEAD"), "1")
            self.assertEqual(git("ls-files"), "")
            self.assertEqual((root / "existing.txt").read_text(encoding="utf-8"), "keep")
            self.assertIn(".agentforge/", (root / ".git" / "info" / "exclude").read_text())
