import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from agentforge.claude_code import consume
from agentforge.coordinators import CodexAdapter
from agentforge.db import Store
from agentforge.outcome_metrics import record, report


class OutcomeMetricsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "state.db")
        self.now = 100_000

    def row(self, key, attempts=(), *, status="completed", reviewed=1, accepted=1,
            integrated=12, kind="code_change", validation="passed", rework=0,
            end=99_999, run="r1"):
        with self.store.connect() as db:
            db.execute("""INSERT INTO tasks(id,title,prompt,created,updated,ended_at,run_id,status,reviewed,
                accepted,rework,validation_status,task_kind,integrated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key,key,key,0,0,end,run,status,reviewed,accepted,rework,validation,kind,integrated))
            for i, usage in enumerate(attempts):
                db.execute("INSERT INTO attempts(id,task_id,number,ended_at,usage) VALUES(?,?,?,?,?)",
                           (key+str(i),key,i,end,json.dumps(usage)))

    def test_counts_proven_successes_and_includes_failures_retries_in_efficiency(self):
        known = {"input_tokens":25,"output_tokens":5,"cached_input_tokens":20,"cost_usd":0.01}
        self.row("ok",[known,known])
        self.row("failure",[known],status="failed")
        self.row("not-integrated",[known],integrated=None)
        self.row("no-review",[known],reviewed=0)
        self.row("read-only",[known],kind="research",integrated=None)
        self.row("rework",[known],rework=1)
        self.row("skipped-validation",[known],validation="skipped")
        self.row("next-window",[known],end=self.now)
        self.row("outside",[known],end=self.now-7201)
        self.row("not-attempted")
        self.row("different-run",[known],run="r2")
        r=report(self.store,2,run_id="r1",now=self.now)
        self.assertEqual(r["successful_tasks"],2)
        self.assertEqual(r["terminal_attempted_tasks"],7)
        self.assertEqual(r["successful_tasks_per_hour"],1)
        self.assertEqual(r["tokens_per_successful_task"],120)
        self.assertAlmostEqual(r["cost_per_successful_task_usd"],.04)

    def test_missing_attempt_price_is_not_zero_but_explicit_zero_is_real(self):
        measured={"input_tokens":20,"output_tokens":2,"cost_usd":0}
        self.row("ok",[measured])
        r=report(self.store,now=self.now)
        self.assertEqual(r["cost_per_successful_task_usd"],0)
        self.row("partial",[measured,{"output_tokens":8}],status="failed")
        r=report(self.store,now=self.now)
        self.assertIsNone(r["cost_per_successful_task_usd"])
        self.assertIsNone(r["tokens_per_successful_task"])
        self.assertEqual(r["coverage"]["tasks_with_tokens"],1)

    def test_empty_and_tool_deduplication_with_half_open_interval(self):
        empty=report(self.store,1,now=self.now)
        self.assertEqual(empty["successful_tasks_per_hour"],0)
        self.assertIsNone(empty["tool_call_success_rate"])
        self.assertIsNone(empty["tokens_per_successful_task"])
        record(self.store,"r1","codex","same",True,at=self.now-3600)
        record(self.store,"r1","codex","same",False,at=self.now-1)
        record(self.store,"r1","claude","same",False,at=self.now-2)
        record(self.store,"r1","codex","later",True,at=self.now)
        record(self.store,"r2","codex","other",True,at=self.now-2)
        record(self.store,"r1","codex",None,True,at=self.now-2)
        r=report(self.store,1,run_id="r1",now=self.now)
        self.assertEqual(r["tool_call_success_rate"],.5)
        self.assertEqual(r["coverage"]["observed_tool_calls"],2)
        with self.assertRaises(ValueError): report(self.store,0)

    def test_coordinator_adapters_report_only_terminal_identified_outcomes(self):
        run=SimpleNamespace(note=Mock(),record_tool_outcome=Mock())
        codex=CodexAdapter()
        for status in ("in_progress","completed","failed"):
            codex.parse_event(run,{"type":"item.completed","item":{"id":status,"type":"mcp_tool_call","status":status}}, {})
        self.assertEqual([c.args for c in run.record_tool_outcome.call_args_list],
                         [("completed",True),("failed",False)])
        run.record_tool_outcome.reset_mock()
        calls={"c1":"mcp__agentforge__agentforge_status"}
        event={"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"c1","is_error":True}]}}
        consume(run,event,calls)
        consume(run,event,calls)
        run.record_tool_outcome.assert_called_once_with("c1",False)
