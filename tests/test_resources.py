import os
import subprocess
import sys
import unittest
from unittest import mock

from agentforge.process_tree import ProcessTree
from agentforge.resources import MB, TreeSampler, limits_from, sample_process_tree

WIN = os.name == 'nt'
ALLOC = 'x = bytearray(600 * 1024 * 1024); x[::4096] = b"1" * len(x[::4096]); print("alive")'


class LimitsFromTests(unittest.TestCase):
    def test_conversion_and_defaults(self):
        self.assertEqual(limits_from(None), {})
        self.assertEqual(limits_from({'memory_mb': None}), {})
        self.assertEqual(limits_from({'memory_mb': 2, 'job_memory_mb': 4, 'cpu_percent': 50}),
                         {'memory_limit': 2 * MB, 'job_memory_limit': 4 * MB, 'cpu_percent': 50})

    def test_invalid(self):
        for bad in ({'memory_mb': 0}, {'memory_mb': -1}, {'memory_mb': True}, {'cpu_percent': 101}, {'cpu_percent': 'x'}):
            with self.assertRaises(ValueError):
                limits_from(bad)


class SampleTests(unittest.TestCase):
    def test_unknown_is_none_not_zero(self):
        r = sample_process_tree('nope')
        self.assertEqual(set(r.values()), {None})
        if not WIN:
            self.assertIsNone(sample_process_tree(os.getpid())['cpu_s'])

    @unittest.skipUnless(WIN, 'ctypes measurement is Windows only')
    def test_samples_self_and_child(self):
        me = sample_process_tree(os.getpid())
        self.assertGreater(me['rss_mb'], 1)
        self.assertGreaterEqual(me['peak_rss_mb'], me['rss_mb'])
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])
        try:
            with_child = sample_process_tree(os.getpid())
            alone = sample_process_tree(child)
        finally:
            child.kill()
            child.wait()
        self.assertGreaterEqual(with_child['processes'], 2)
        self.assertEqual(alone['processes'], 1)

    @unittest.skipUnless(WIN, 'ctypes measurement is Windows only')
    def test_sampler_catches_child_cpu_and_memory(self):
        s = TreeSampler(interval=0.05)
        s.start()
        subprocess.run([sys.executable, '-c', 'x = bytearray(40 * 1024 * 1024); x[::4096] = b"1" * len(x[::4096])\n'
                        'import time; t = time.time()\nwhile time.time() - t < 0.5: pass'])
        s.stop()
        r = s.result()
        self.assertGreater(r['children_peak_rss_mb'], 10)
        self.assertGreater(r['children_cpu_s'], 0.1)

    @unittest.skipUnless(WIN, 'result() needs the Windows stats')
    def test_children_peak_is_concurrent_not_sum_of_peaks(self):
        polls = iter([{2: (100 * MB, 0, 1.0), 3: (100 * MB, 0, 0.5)}, {3: (150 * MB, 0, 0.75)}])
        stats = {}
        with mock.patch('agentforge.resources._tree', lambda root: [root, *stats]), \
                mock.patch('agentforge.resources._stats', lambda pid: stats.get(pid, (MB, MB, 0.0))):
            s = TreeSampler(root=1)
            for _ in range(2):
                stats.clear()
                stats.update(next(polls))
                s._poll()
            r = s.result()
        self.assertEqual(r['children_peak_rss_mb'], 200.0)
        self.assertEqual(r['children_cpu_s'], 1.75)

    @unittest.skipIf(WIN, 'non-Windows behaviour')
    def test_sampler_unknown_off_windows(self):
        s = TreeSampler()
        s.start()
        s.stop()
        self.assertEqual(set(s.result().values()), {None})


class LimitTests(unittest.TestCase):
    def run_child(self, **limits):
        tree = ProcessTree()
        try:
            proc = tree.launch([sys.executable, '-c', ALLOC], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, **limits)
            out = proc.communicate(timeout=60)[0]
            return tree, proc.returncode, out
        finally:
            tree.close()

    def test_no_limits_unchanged(self):
        tree = ProcessTree()
        proc = tree.launch([sys.executable, '-c', 'pass'])
        proc.wait()
        tree.close()
        self.assertEqual((tree.applied, tree.limit_errors), ({}, {}))

    @unittest.skipIf(WIN, 'non-Windows behaviour')
    def test_unsupported_reported(self):
        tree, code, _ = self.run_child(memory_limit=100 * MB)
        self.assertEqual((tree.applied, tree.limit_errors), ({}, {'process_memory_bytes': 'unsupported'}))
        self.assertEqual(code, 0)

    @unittest.skipUnless(WIN, 'Job Object limits are Windows only')
    def test_memory_limit_kills_allocating_child(self):
        tree, code, out = self.run_child(memory_limit=150 * MB)
        self.assertEqual(tree.applied, {'process_memory_bytes': 150 * MB})
        self.assertNotEqual(code, 0)
        self.assertNotIn('alive', out)
        _, code, out = self.run_child()
        self.assertEqual((code, out.strip()), (0, 'alive'))

    @unittest.skipUnless(WIN, 'Job Object limits are Windows only')
    def test_cpu_cap_reported_only_if_applied(self):
        tree, code, _ = self.run_child(cpu_percent=50)
        self.assertEqual(code, 0)
        self.assertEqual(set(tree.applied) | set(tree.limit_errors), {'cpu_percent'})
        self.assertTrue(tree.applied.get('cpu_percent') == 50 or 'cpu_percent' in tree.limit_errors)


if __name__ == '__main__':
    unittest.main()
