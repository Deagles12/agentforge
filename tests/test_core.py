import tempfile
import unittest
from pathlib import Path

from agentforge.config import Settings, is_worker_process, validate_workspace
from agentforge.db import Store
from agentforge.providers import Model, choose_model, parse_opencode_models
from agentforge.mcp_server import TOOLS


class ConfigTests(unittest.TestCase):
    def test_paid_models_are_not_routed_by_default(self):
        settings = Settings()
        models = [
            Model("opencode", "opencode/free-one", free=True),
            Model("openrouter", "openrouter/paid-one", free=False),
        ]
        self.assertEqual(choose_model(models, settings).id, "opencode/free-one")

    def test_workspace_path_must_be_a_git_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                validate_workspace(Path(folder))

    def test_retry_limit_is_at_most_two(self):
        self.assertEqual(Settings(retries=99).retries,2)

    def test_agentforge_mcp_worker_guard_detects_nested_workers(self):
        from unittest.mock import patch
        with patch("agentforge.config.os.environ", {"AGENTFORGE_WORKER": "1"}):
            self.assertTrue(is_worker_process())

    def test_mcp_exposes_scoped_validation_and_review_tools(self):
        tools={tool["name"]:tool for tool in TOOLS}
        enqueue=tools["agentforge_enqueue"]["inputSchema"]["properties"]
        self.assertIn("tests",enqueue)
        self.assertIn("files",enqueue)
        self.assertIn("agentforge_review",tools)


class ProviderTests(unittest.TestCase):
    def test_opencode_model_lines_are_parsed_without_credentials(self):
        models = parse_opencode_models("opencode/beam-free\nopenrouter/vendor:free\n")
        self.assertEqual([m.id for m in models], ["opencode/beam-free", "openrouter/vendor:free"])
        self.assertTrue(all(m.free for m in models))


class StoreTests(unittest.TestCase):
    def test_run_stages_counts_all_retries_and_exhausted_attempts_in_one_run(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state.db")
            for index, (run_id, status) in enumerate([
                ("current", "retry_wait"), ("current", "retry_wait"),
                ("current", "recovery_exhausted"), ("current", "queued"),
                ("other", "retry_wait"), ("other", "recovery_exhausted"),
            ]):
                task = store.add_task(f"task {index}", "fixture", run_id=run_id)
                store.update_task(task, status=status)
            stages = store.run_stages("current")
            self.assertEqual(stages["tasks"], 4)
            self.assertEqual(stages["retry_wait"], 2)
            self.assertEqual(stages["recovery_exhausted"], 1)
            no_tasks = store.run_stages("empty")
            self.assertEqual((no_tasks["retry_wait"], no_tasks["recovery_exhausted"]), (0, 0))

    def test_task_dependencies_reject_cycles_and_usage_is_not_invented(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state.db")
            a = store.add_task("first", "one")
            b = store.add_task("second", "two", depends_on=[a])
            with self.assertRaises(ValueError):
                store.add_dependency(a, b)
            snapshot = store.snapshot()
            self.assertEqual(len(snapshot["tasks"]), 2)
            self.assertIsNone(snapshot["usage"]["input_tokens"])
            self.assertIsNone(snapshot["usage"]["cost_usd"])

    def test_review_feedback_builds_model_quality_history_from_actual_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/"state.db")
            task=store.add_task("bounded fix","fix one typo",context="one sentence",files=["src/a.py"])
            store.update_task(task,model="opencode/beam-free",input_tokens=20,output_tokens=8)
            store.record_review(task,accepted=True,rework=False)
            stats=store.model_stats()
            entry=stats["opencode/beam-free"]
            self.assertEqual({key:entry[key] for key in ("reviewed","accepted","rework","tokens")},{"reviewed":1,"accepted":1,"rework":0,"tokens":28})
            self.assertEqual(entry["tokens_per_success"],28)

    def test_task_records_deterministic_validation_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/"state.db")
            task=store.add_task("validated","change",tests=["tests.test_small"])
            self.assertEqual(store.ready_tasks(1)[0]["tests_json"],'["tests.test_small"]')


if __name__ == "__main__":
    unittest.main()
