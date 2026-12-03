import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from agentforge.db import Store
from agentforge.runtime import exclude_state


class NativeFallbackTests(unittest.TestCase):
    def test_rate_limited_failure_is_detected(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            task = store.add_task('Fixture','Build it')
            self.assertFalse(store.rate_limited_since(0))
            store.log(task,'INFO','{"type":"retry","error":{"type":"provider.rate_limit"}}')
            with store.connect() as db:
                db.execute("UPDATE tasks SET status='failed',updated=? WHERE id=?",(time.time(),task))
            self.assertTrue(store.rate_limited_since(time.time()-60))
            self.assertFalse(store.rate_limited_since(time.time()+60))

    def test_state_folder_is_excluded_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(['git','init','-q',str(root)],check=True)
            exclude_state(root)
            exclude_state(root)
            lines = (root/'.git'/'info'/'exclude').read_text(encoding='utf-8').splitlines()
            self.assertEqual(lines.count('.agentforge/'),1)


if __name__ == '__main__':
    unittest.main()
