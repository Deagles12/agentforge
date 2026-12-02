import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentforge.folder_picker import resolve_project


class FolderPickerTests(unittest.TestCase):
    def test_desktop_alias_uses_user_desktop_not_current_repo(self):
        with tempfile.TemporaryDirectory() as folder:
            desktop = Path(folder).resolve()
            with patch("agentforge.folder_picker.desktop_path", return_value=desktop), \
                 patch("agentforge.folder_picker.validate_workspace", return_value=desktop):
                self.assertEqual(resolve_project("Desktop"), desktop)

    def test_unknown_relative_path_is_not_resolved_inside_agentforge(self):
        with self.assertRaisesRegex(ValueError, "Огляд"):
            resolve_project("unknown-project")

    def test_non_git_folder_has_friendly_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch("agentforge.folder_picker.validate_workspace", side_effect=ValueError("not git")):
                with self.assertRaisesRegex(ValueError, "Git-проєктом"):
                    resolve_project(folder)

    def test_quoted_absolute_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch("agentforge.folder_picker.validate_workspace", return_value=root):
                self.assertEqual(resolve_project('"' + str(root) + '"'), root)
