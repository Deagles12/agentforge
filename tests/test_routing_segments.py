import tempfile
import unittest
from pathlib import Path

from agentforge.db import Store, stack_of
from agentforge.routing import rank_models

M=lambda *ids:[{"id":i,"free":True} for i in ids]
ids=lambda rows:[r["id"] for r in rows]


def seg(ok,n):
    return {"attempts":n,"ok_attempts":ok}


class SegmentRankingTests(unittest.TestCase):
    def test_segment_with_enough_samples_overrides_global(self):
        glob={"a":{"reviewed":20,"accepted":20,"attempts":20,"ok_attempts":20},"b":{"reviewed":10,"accepted":7,"attempts":10,"ok_attempts":7}}
        self.assertEqual(ids(rank_models(M("a","b"),glob)),["a","b"])
        rows=rank_models(M("a","b"),glob,kind="test",segment_stats={"a":seg(0,12),"b":seg(12,12)})
        self.assertEqual(ids(rows),["b","a"])
        self.assertEqual((rows[0]["source"],rows[0]["segment"],rows[0]["segment_samples"]),("segment","test/*",12))

    def test_sparse_segment_shrinks_to_global_prior(self):
        glob={"a":{"reviewed":20,"accepted":20,"attempts":20,"ok_attempts":20},"b":{"reviewed":10,"accepted":5,"attempts":10,"ok_attempts":5}}
        rows=rank_models(M("a","b"),glob,kind="test",segment_stats={"a":seg(0,1)})
        self.assertEqual(ids(rows),["a","b"])
        by={r["id"]:r for r in rows}
        self.assertEqual(by["a"]["source"],"global-prior")
        self.assertEqual(by["b"]["source"],"global-prior")
        self.assertGreater(by["a"]["score"],rank_models(M("a"),glob,segment_stats={"a":seg(0,12)})[0]["score"])

    def test_no_history_is_trial(self):
        self.assertEqual(rank_models(M("n"),{},stack="py",segment_stats={})[0]["source"],"trial")

    def test_good_at_python_bad_at_js_ranks_per_stack(self):
        py={"a":seg(10,10),"b":seg(2,10)}
        js={"a":seg(2,10),"b":seg(10,10)}
        glob={m:{"reviewed":10,"accepted":6,"attempts":20,"ok_attempts":12} for m in "ab"}
        self.assertEqual(ids(rank_models(M("a","b"),glob,stack="py",segment_stats=py)),["a","b"])
        self.assertEqual(ids(rank_models(M("a","b"),glob,stack="js",segment_stats=js)),["b","a"])

    def test_needs_tools_and_context_exclude_known_models(self):
        caps={"t":{"tools":True,"context":8000},"n":{"tools":False,"context":200000},"s":{"tools":True,"context":1000}}
        self.assertEqual(ids(rank_models(M("t","n","s"),{},capabilities=caps,needs_tools=True)),["s","t"])
        self.assertEqual(ids(rank_models(M("t","n","s"),{},capabilities=caps,min_context=4000)),["n","t"])
        rows=rank_models(M("n"),{},capabilities=caps,needs_tools=True,include_excluded=True)
        self.assertEqual(rows[0]["excluded"],"no tool support")

    def test_unknown_capability_is_kept_and_flagged(self):
        rows=rank_models(M("x","t"),{},capabilities={"t":{"tools":True,"context":9000}},needs_tools=True,min_context=4000)
        by={r["id"]:r for r in rows}
        self.assertEqual((by["x"]["capability"],by["t"]["capability"]),("unknown","ok"))
        self.assertIsNone(by["x"]["excluded"])
        self.assertEqual(rank_models(M("x"),{},capabilities=None,needs_tools=True)[0]["capability"],"unknown")

    def test_old_signatures_still_work(self):
        rows=rank_models(M("a"),{},kind="code_change")
        self.assertEqual(rows[0]["kind_tasks"],0)
        self.assertNotIn("capability",rows[0])
        self.assertEqual(rank_models(M("a"),{},free_only=True,cooldowns=None)[0]["source"],"trial")


class StackStatsTests(unittest.TestCase):
    def test_stack_of(self):
        self.assertEqual(stack_of('["a.py","b.PY","c.js"]'),"py")
        self.assertIsNone(stack_of('["Makefile"]'))
        self.assertIsNone(stack_of("bad"))

    def test_model_stats_segments_by_stack(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/"state.db")
            for files in (["x.py"],["y.js"]):
                task=store.add_task("t","p",files=files)
                a=store.begin_attempt(task,"m")
                store.finish_attempt(a["attempt_id"],a["generation"],exit_code=0)
            self.assertEqual(store.model_stats()["m"]["attempts"],2)
            self.assertEqual(store.model_stats(stack="py")["m"]["attempts"],1)
            self.assertEqual(store.model_stats("code_change","ts"),{})
