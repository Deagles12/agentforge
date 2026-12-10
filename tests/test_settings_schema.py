import json
import tempfile
import unittest
from pathlib import Path

from agentforge.config import SCHEMA_VERSION, Settings


class SettingsSchemaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "settings.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_v1_file_without_version_migrates(self):
        self.write({"max_workers": 2})
        s = Settings.load(self.path)
        self.assertEqual((s.max_workers, s.schema_version, s.worktree_retention_days), (2, SCHEMA_VERSION, 14))

    def test_v2_loads(self):
        self.write({"schema_version": 2, "worktree_retention_days": 3})
        self.assertEqual(Settings.load(self.path).worktree_retention_days, 3)

    def test_too_new_refused(self):
        self.write({"schema_version": SCHEMA_VERSION + 1})
        with self.assertRaisesRegex(ValueError, "newer than supported"):
            Settings.load(self.path)

    def test_unknown_keys_reported_not_persisted(self):
        self.write({"max_workers": 2, "bogus": 1, "zzz": 2})
        with self.assertLogs("agentforge.config", "WARNING"):
            s = Settings.load(self.path)
        self.assertEqual(s.unknown_keys, ("bogus", "zzz"))
        s.save(self.path)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("bogus", saved)
        self.assertNotIn("unknown_keys", saved)
        self.assertEqual(saved["schema_version"], SCHEMA_VERSION)

    def test_roundtrip(self):
        Settings(max_workers=4, worktree_retention_days=7).save(self.path)
        s = Settings.load(self.path)
        self.assertEqual((s.max_workers, s.worktree_retention_days, s.unknown_keys), (4, 7, ()))

    def test_invalid_values(self):
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                Settings(worktree_retention_days=bad)
        self.write({"schema_version": "x"})
        with self.assertRaises(ValueError):
            Settings.load(self.path)


if __name__ == "__main__":
    unittest.main()
