import tempfile
import time
import unittest
from pathlib import Path

from agentforge.config import Settings, worker_limits
from agentforge.db import Store
from agentforge.orchestrator import launch_worker
from agentforge.process_tree import ProcessTree
from agentforge.resources import limits_from
from unittest.mock import patch
from tests.test_recovery_flow import FlowBase


class LimitKeyTests(unittest.TestCase):
    KEYS = ('memory_mb', 'job_memory_mb', 'cpu_percent')

    def test_resource_limits_default_to_none_and_validate(self):
        self.assertEqual([worker_limits(None)[k] for k in self.KEYS], [None] * 3)
        self.assertEqual(Settings(worker_limits={'memory_mb': 512, 'cpu_percent': 50.5}).worker_limits['memory_mb'], 512)
        for key in self.KEYS:
            for bad in (0, -1, True, 'x'):
                with self.assertRaises(ValueError):
                    worker_limits({key: bad})
        with self.assertRaises(ValueError):
            worker_limits({'cpu_percent': 101})
        with self.assertRaises(ValueError):
            worker_limits({'max_iterations': None})

    def test_launch_receives_limit_kwargs(self):
        with patch.object(ProcessTree, 'launch') as launch:
            launch_worker(['x'], Path('.'), {}, limits_from({'memory_mb': 256, 'cpu_percent': 40}))
        kwargs = launch.call_args.kwargs
        self.assertEqual((kwargs['memory_limit'], kwargs['cpu_percent']), (256 * 2 ** 20, 40))
        with patch.object(ProcessTree, 'launch') as launch:
            launch_worker(['x'], Path('.'), {})
        self.assertNotIn('memory_limit', launch.call_args.kwargs)


class CrossProcessWakeTests(FlowBase):
    def test_enqueue_from_another_store_wakes_the_scheduler_quickly(self):
        agent = self.agent(max_workers=1)
        agent.start()
        time.sleep(0.5)  # the scheduler is now idle in its wait
        other = Store(agent.store.path)
        began = time.monotonic()
        self.plan({})
        task = other.add_task('late', 'Task: late')
        deadline = began + 0.9
        while time.monotonic() < deadline and agent.store.task(task)['status'] == 'queued':
            time.sleep(0.02)
        self.assertNotEqual(agent.store.task(task)['status'], 'queued')

    def test_stamp_changes_on_enqueue(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 's.sqlite3')
            before = store.wake_stamp()
            time.sleep(0.02)
            store.add_task('t', 'p')
            self.assertGreater(store.wake_stamp(), before)


if __name__ == '__main__':
    unittest.main()
