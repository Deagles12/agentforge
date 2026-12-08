import json
import tempfile
import unittest
from pathlib import Path

from agentforge.recovery import CooldownRegistry


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class CooldownPersistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / 'sub' / 'cooldowns.json'
        self.wall = Clock()

    def make(self, mono=None):
        # monotonic clock restarts from an unrelated value after a "restart"; wall clock keeps going
        return CooldownRegistry(mono or Clock(), 600.0, path=self.file, wall=self.wall)

    def test_restart_reads_file(self):
        self.make().trip('model:a', 100)
        self.wall.t += 40
        other = Clock()
        other.t = 5.0
        reg = self.make(other)
        self.assertTrue(reg.is_open('model:a'))
        self.assertAlmostEqual(reg.remaining('model:a'), 60, places=3)
        self.assertFalse(reg.allow('model:a'))

    def test_success_is_persisted(self):
        reg = self.make()
        reg.trip('model:a', 100)
        reg.record_success('model:a')
        self.assertEqual(json.loads(self.file.read_text()), {})
        self.assertTrue(self.make().allow('model:a'))

    def test_expired_becomes_half_open_then_dropped(self):
        self.make().trip('model:a', 100)
        self.wall.t += 150  # cooldown over, less than one duration later
        reg = self.make()
        self.assertEqual(reg.snapshot()['model:a']['state'], 'half_open')
        self.assertTrue(reg.allow('model:a'))
        self.assertFalse(reg.allow('model:a'))  # one probe only
        self.wall.t += 500  # long past: fully recovered, entry dropped
        self.assertEqual(self.make().snapshot(), {})

    def test_corrupt_or_missing_file_starts_empty(self):
        self.assertEqual(self.make().snapshot(), {})
        for junk in ('{not json', '[1, 2]', '{"k": {"until_wall": "x"}}', '{"k": 5}'):
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(junk)
            reg = self.make()
            self.assertEqual(reg.snapshot(), {})
            reg.trip('model:a', 50)
            self.assertTrue(self.make().is_open('model:a'))

    def test_default_is_in_memory(self):
        reg = CooldownRegistry(Clock())
        reg.trip('x')
        self.assertTrue(reg.is_open('x'))
        self.assertIsNone(reg._path)

    def test_persistent_uses_registry_dir(self):
        reg = CooldownRegistry.persistent()
        self.assertEqual(reg._path.name, 'cooldowns.json')
        import os
        self.assertEqual(reg._path.parent, Path(os.environ['AGENTFORGE_REGISTRY']).parent)


if __name__ == '__main__':
    unittest.main()
