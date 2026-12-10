import os
import sys
import unittest
from unittest.mock import patch

from agentforge.adapters import Event, OpenCodeAdapter
from agentforge.orchestrator import launch_worker
from agentforge.recovery import Category
from tests.test_recovery_flow import FlowBase


class FakeAdapter(OpenCodeAdapter):
    """Plain-text protocol: 'tick' is progress, 'hb' an empty heartbeat, 'use N' usage, 'r429' a rate-limit retry."""
    name = 'fake'

    def events(self, line):
        word, _, arg = line.strip().partition(' ')
        if word == 'use':
            return Event('usage', usage={'input_tokens': int(arg)})
        if word == 'r429':
            return Event('retry', status=429)
        if word in ('tick', 'hb', 'boom'):
            return Event({'tick': 'progress', 'hb': 'heartbeat', 'boom': 'error'}[word], error='boom' if word == 'boom' else None)
        return None

    def normalize_error(self, output):
        return output.replace('GATEWAY-X', '429 rate limit exceeded')


class AdapterEventTests(FlowBase):
    POLICY = {**FlowBase.POLICY, 'startup_timeout': 3.0, 'idle_timeout': 1.0}

    def run_script(self, body, adapter=None):
        agent = self.agent()
        task_id = agent.store.add_task('t', 'p')
        attempt = agent.store.begin_attempt(task_id, 'm')
        script = "import time,sys\ndef p(s):\n    print(s,flush=True)\n" + body
        # Windows needs SystemRoot even for an otherwise isolated child process.
        env = {'SystemRoot': os.environ['SystemRoot']} if sys.platform == 'win32' else {}
        process = launch_worker([sys.executable, '-c', script], self.repo, env)
        usage, total = {}, {}
        result = agent._supervise(task_id, attempt['attempt_id'], attempt['generation'], process, 'openrouter/m', usage, total,
                                  adapter or FakeAdapter())
        return agent, result, usage

    def test_heartbeats_do_not_count_as_progress(self):
        _, (verdict, *_), _ = self.run_script("p('tick')\nfor _ in range(30):\n    p('hb'); time.sleep(0.2)\n")
        self.assertEqual(verdict, 'idle')

    def test_progress_events_keep_the_worker_alive(self):
        _, (verdict, code, *_), _ = self.run_script("for _ in range(10):\n    p('tick'); time.sleep(0.2)\n")
        self.assertEqual((verdict, code), (None, 0))

    def test_opencode_adapter_ignores_non_json_lines(self):
        _, (verdict, *_), _ = self.run_script("for _ in range(30):\n    p('tick'); time.sleep(0.2)\n", OpenCodeAdapter())
        self.assertEqual(verdict, 'startup')

    def test_usage_event_is_accumulated(self):
        _, _, usage = self.run_script("p('use 7')\np('use 5')\n")
        self.assertEqual(usage['input_tokens'], 12)

    def test_first_429_retry_event_kills_the_worker(self):
        _, (verdict, _, _, rate_line, _), _ = self.run_script("p('tick')\np('r429')\ntime.sleep(30)\n")
        self.assertEqual((verdict, rate_line), ('rate', 'r429'))

    def test_normalize_error_drives_classification(self):
        agent = self.agent()
        patcher = patch.object(agent, '_cancel_requested', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        wt = agent.worktrees / 'x'
        wt.mkdir(parents=True)
        signal = [('error', 'GATEWAY-X')]
        with self.subTest('exit code'):
            failure = agent._failure({'id': 'x'}, 'exit', 1, [], None, wt, None, signal, FakeAdapter())
            self.assertIs(failure.category, Category.MODEL_RATE_LIMIT)
        with self.subTest('rate verdict'):
            failure = agent._failure({'id': 'x'}, 'rate', None, [], 'GATEWAY-X', wt, None, (), FakeAdapter())
            self.assertIs(failure.category, Category.MODEL_RATE_LIMIT)
        with self.subTest('default adapter keeps the raw text'):
            failure = agent._failure({'id': 'x'}, 'exit', 1, [], None, wt, None, signal)
            self.assertIs(failure.category, Category.TRANSIENT)


if __name__ == '__main__':
    unittest.main()
