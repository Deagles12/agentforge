import tempfile
import unittest
from pathlib import Path
import subprocess
from unittest.mock import patch

from agentforge.orchestrator import AgentForge, launch_worker, parse_usage_events, run_validation, validate_test_modules, validation_environment, worker_slots


class OrchestratorTests(unittest.TestCase):
    def test_worker_limit_is_clamped_to_one_through_five(self):
        self.assertEqual(worker_slots(0), 1)
        self.assertEqual(worker_slots(99), 5)
        self.assertEqual(worker_slots(3), 3)

    def test_usage_is_read_only_from_provider_events(self):
        rows = [
            '{"type":"step_finish","part":{"cost":0.002,"tokens":{"input":12,"output":7,"cache":{"read":5,"write":2}}}}',
            'plain text without usage',
        ]
        self.assertEqual(parse_usage_events(rows), {"input_tokens": 19, "output_tokens": 7, "cost_usd": 0.002})
        self.assertEqual(parse_usage_events(["no stats"]), {"input_tokens": None, "output_tokens": None, "cost_usd": None})

    def test_worker_context_is_bounded_and_sensitive_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch("agentforge.orchestrator.validate_workspace",return_value=root):agent=AgentForge(root)
            with self.assertRaises(ValueError):agent.enqueue("bad","task",files=["../outside.py"])
            with self.assertRaises(ValueError):agent.enqueue("secret","task",files=[".env"])
            task_id=agent.enqueue("small","task",context="x"*5000,files=["src/a.py"])
            task=agent.store.ready_tasks(1)[0]
            self.assertEqual(task["id"],task_id)
            self.assertLessEqual(len(task["context"]),4000)

    def test_worker_prompt_rejects_secret_material(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch("agentforge.orchestrator.validate_workspace",return_value=root):agent=AgentForge(root)
            with self.assertRaises(ValueError):agent.enqueue("secret","use this",context="api_key=sk-12345678901234567890")

    def test_worker_stdin_cannot_consume_mcp_protocol_messages(self):
        with patch("agentforge.orchestrator.ProcessTree.launch") as popen:
            launch_worker(["opencode","run"],Path.cwd(),{})
            self.assertIs(popen.call_args.kwargs["stdin"],subprocess.DEVNULL)

    def test_validation_uses_only_python_module_names(self):
        self.assertEqual(validate_test_modules(["tests.test_small"]),["tests.test_small"])
        with self.assertRaises(ValueError):validate_test_modules(["tests; Remove-Item *"])

    def test_host_runs_only_requested_unittest_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            tests=Path(folder)/"tests";tests.mkdir();(tests/"__init__.py").write_text("")
            (tests/"test_target.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertEqual(2,1+1)\n")
            result=run_validation(Path(folder),["tests.test_target"])
            self.assertEqual(result.returncode,0)
            self.assertIn("test_ok",result.stderr+result.stdout)

    def test_validation_process_does_not_inherit_provider_secrets(self):
        env=validation_environment({"PATH":"path","SYSTEMROOT":"root","OPENAI_API_KEY":"secret"})
        self.assertEqual(env["PATH"],"path")
        self.assertNotIn("OPENAI_API_KEY",env)


if __name__ == "__main__":
    unittest.main()
