import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge import model_catalog, providers
from agentforge.db import Store
from agentforge.routing import rank_models, recommend_route, route_args


def rank(models, stats, **kwargs):
    return [row["id"] for row in rank_models([{"id":m,"free":True} for m in models],stats,**kwargs)]


class RankingTests(unittest.TestCase):
    def test_model_with_more_accepted_tasks_does_not_rank_below_one_with_a_single_task(self):
        stats={"busy":{"reviewed":20,"accepted":20,"tokens":400000,"tokens_per_success":20000},
               "lucky":{"reviewed":1,"accepted":1,"tokens":500,"tokens_per_success":500}}
        self.assertEqual(rank(["lucky","busy"],stats),["busy","lucky"])

    def test_failed_attempts_count_against_a_model(self):
        clean={"reviewed":4,"accepted":4,"attempts":4,"ok_attempts":4}
        flaky={"reviewed":4,"accepted":4,"attempts":20,"ok_attempts":4,"failure_rate":0.8}
        rows=rank_models([{"id":"flaky","free":True},{"id":"clean","free":True}],{"clean":clean,"flaky":flaky})
        self.assertEqual([r["id"] for r in rows],["clean","flaky"])
        self.assertEqual(rows[1]["failure_rate"],0.8)

    def test_attempts_alone_rank_a_model_that_was_never_reviewed(self):
        stats={"failing":{"attempts":6,"ok_attempts":0},"working":{"attempts":6,"ok_attempts":6}}
        self.assertEqual(rank(["failing","working"],stats),["working","failing"])

    def test_unknown_model_gets_an_uncertain_trial_score_not_zero(self):
        rows=rank_models([{"id":"new","free":True},{"id":"bad","free":True},{"id":"good","free":True}],
                         {"bad":{"reviewed":5,"accepted":0},"good":{"reviewed":10,"accepted":9}})
        by_id={r["id"]:r for r in rows}
        self.assertGreater(by_id["new"]["score"],0)
        self.assertTrue(by_id["new"]["trial"])
        self.assertFalse(by_id["good"]["trial"])
        self.assertGreater(by_id["new"]["uncertainty"],by_id["good"]["uncertainty"])
        self.assertEqual([r["id"] for r in rows],["good","new","bad"])

    def test_token_and_latency_penalties_are_bounded(self):
        stats={"a":{"reviewed":10,"accepted":10,"tokens_per_success":1000,"avg_duration":10},
               "b":{"reviewed":10,"accepted":10,"tokens_per_success":10**9,"avg_duration":10**9},
               "c":{"reviewed":10,"accepted":10,"tokens_per_success":1000,"avg_duration":10}}
        rows={r["id"]:r["score"] for r in rank_models([{"id":i,"free":True} for i in stats],stats)}
        self.assertAlmostEqual(rows["a"]-rows["b"],0.25,places=6)

    def test_cooldown_pushes_a_model_to_the_end_but_keeps_it(self):
        cool=SimpleNamespace(is_open=lambda key:key=="model:best")
        stats={"best":{"reviewed":10,"accepted":10},"other":{"reviewed":5,"accepted":3}}
        rows=rank_models([{"id":"best","free":True},{"id":"other","free":True}],stats,cooldowns=cool)
        self.assertEqual([r["id"] for r in rows],["other","best"])
        self.assertEqual([r["cooling"] for r in rows],[False,True])

    def test_paid_models_are_filtered_and_ties_sort_by_id(self):
        rows=rank_models([{"id":"b","free":True},{"id":"a","free":True},{"id":"p","free":False}],{})
        self.assertEqual([r["id"] for r in rows],["a","b"])


class StoreStatsTests(unittest.TestCase):
    def test_model_stats_counts_failed_attempts_and_tokens_per_success(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/"state.db")
            task=store.add_task("t","p")
            first=store.begin_attempt(task,"m1")
            store.finish_attempt(first["attempt_id"],first["generation"],exit_code=1,category="rate_limit")
            second=store.begin_attempt(task,"m1")
            store.finish_attempt(second["attempt_id"],second["generation"],exit_code=0)
            store.update_task(task,status="completed",input_tokens=30,output_tokens=10)
            stat=store.model_stats()["m1"]
            self.assertEqual((stat["attempts"],stat["ok_attempts"]),(2,1))
            self.assertEqual(stat["fail_by_category"],{"rate_limit":1})
            self.assertEqual(stat["failure_rate"],0.5)
            self.assertEqual(stat["tokens_per_success"],40)
            self.assertEqual(stat["tasks_by_kind"],{"code_change":1})
            self.assertIsNotNone(stat["avg_duration"])
            self.assertEqual(store.model_stats("research"),{})


class RoutingTests(unittest.TestCase):
    def test_structured_fields_take_precedence_over_regexes(self):
        self.assertEqual(recommend_route("implement the parser",deterministic=True)["route"],"script")
        off=recommend_route("Run the existing unit tests",deterministic=False,independent=True,complexity="low",risk="low")
        self.assertEqual(off["route"],"trial")
        explicit=recommend_route("rework authentication helper",independent=True,complexity="low",risk="low")
        self.assertEqual(explicit["route"],"trial")

    def test_regex_fallback_says_so(self):
        script=recommend_route("Run the existing unit tests")
        self.assertEqual(script["route"],"script")
        self.assertIn("fallback",script["reason"])
        risky=recommend_route("change authentication",independent=True,complexity="low")
        self.assertEqual(risky["route"],"codex")
        self.assertIn("fallback",risky["reason"])
        self.assertNotIn("fallback",recommend_route("x",risk="high")["reason"])

    def test_research_with_low_risk_can_use_workers(self):
        base=dict(independent=True,complexity="low",risk="low",task_kind="research")
        self.assertEqual(recommend_route("summarise module",**base)["route"],"trial")
        self.assertEqual(recommend_route("summarise module",accepted_rate=0.9,samples=4,**base)["route"],"worker")

    def test_large_scope_stays_with_codex_and_cites_the_cap(self):
        base=dict(independent=True,complexity="low",risk="low",accepted_rate=1.0,samples=9)
        files=recommend_route("edit",files=[f"f{i}.py" for i in range(9)],**base)
        self.assertEqual(files["route"],"codex")
        self.assertIn("8",files["reason"])
        context=recommend_route("edit",context_tokens=60001,**base)
        self.assertEqual(context["route"],"codex")
        self.assertIn("60000",context["reason"])
        self.assertEqual(recommend_route("edit",files=["a.py"],context_tokens=100,**base)["route"],"worker")

    def test_route_args_drops_missing_values(self):
        self.assertEqual(route_args({"prompt":"p","risk":"low","files":None,"deterministic":False}),{"risk":"low","deterministic":False})


class CatalogCacheTests(unittest.TestCase):
    def setUp(self):
        providers.invalidate_catalog()
        providers._flags_cache.clear()
        for target,value in (("worker_environment",{"PATH":""}),("read_key",None),
                             ("resolve_opencode","/fake/opencode")):
            patcher=patch.object(providers,target,**({"return_value":value}))
            patcher.start(); self.addCleanup(patcher.stop)

    @staticmethod
    def result(stdout="openrouter/a:free\n",code=0,stderr=""):
        return SimpleNamespace(stdout=stdout,stderr=stderr,returncode=code)

    def test_second_call_uses_the_cache_and_force_refreshes(self):
        with patch.object(providers.subprocess,"run",return_value=self.result()) as run:
            first,_=providers.discover_models()
            second,_=providers.discover_models()
            self.assertEqual(first,second)
            self.assertEqual(run.call_count,1)
            providers.discover_models(force=True)
            self.assertEqual(run.call_count,2)
            providers.invalidate_catalog()
            providers.discover_models()
            self.assertEqual(run.call_count,3)

    def test_concurrent_callers_share_one_subprocess_call(self):
        def slow(*args,**kwargs):
            time.sleep(0.2)
            return self.result()
        out=[]
        with patch.object(providers.subprocess,"run",side_effect=slow) as run:
            threads=[threading.Thread(target=lambda:out.append(providers.discover_models())) for _ in range(6)]
            for t in threads:t.start()
            for t in threads:t.join()
        self.assertEqual(run.call_count,1)
        self.assertEqual(len(out),6)
        self.assertTrue(all(models and error is None for models,error in out))

    def test_failures_are_not_cached(self):
        with patch.object(providers.subprocess,"run",return_value=self.result("",1,"boom")) as run:
            self.assertEqual(providers.discover_models()[1],"boom")
            providers.discover_models()
            self.assertEqual(run.call_count,2)

    def test_stale_value_is_served_when_a_refresh_fails(self):
        with patch.object(providers,"CATALOG_TTL",0.05):
            with patch.object(providers.subprocess,"run",return_value=self.result()):
                good,_=providers.discover_models()
            time.sleep(0.07)
            with patch.object(providers.subprocess,"run",return_value=self.result("",1,"down")):
                models,error=providers.discover_models()
            self.assertEqual(models,good)
            self.assertIn("stale",error)
            self.assertIn("down",error)
            time.sleep(0.1)
            with patch.object(providers.subprocess,"run",return_value=self.result("",1,"down")):
                self.assertEqual(providers.discover_models(),([],"down"))

    def test_isolation_flags_are_cached_per_executable(self):
        out=self.result("  --standalone\n  --pure\n")
        with patch.object(providers.subprocess,"run",return_value=out) as run:
            self.assertEqual(providers.cached_isolation_flags("/fake/opencode",{}),["--standalone","--pure"])
            self.assertEqual(providers.cached_isolation_flags("/fake/opencode",{}),["--standalone","--pure"])
            self.assertEqual(run.call_count,1)
            providers.cached_isolation_flags("/other/opencode",{})
            self.assertEqual(run.call_count,2)


class OpenRouterCatalogTests(unittest.TestCase):
    ROWS=[
        {"id":"x/free:free","pricing":{"prompt":"0","completion":"0","request":"0"},"supported_parameters":["tools","temperature"],"context_length":32000},
        {"id":"x/paid","pricing":{"prompt":"0.001","completion":"0","request":"0"},"supported_parameters":["tools"],"context_length":8000},
        {"id":"x/notools:free","pricing":{"prompt":"0","completion":"0","request":"0"},"supported_parameters":["temperature"],"context_length":4000},
        {"id":"x/nopricing:free","supported_parameters":["tools"]},
    ]

    def setUp(self):
        model_catalog._cache.update(at=None,value=None)
        self.calls=[]

    def opener(self,rows=None,fail=False):
        def open_url(url,timeout=None):
            self.calls.append((url,timeout))
            if fail:raise OSError("offline")
            return io.BytesIO(json.dumps({"data":self.ROWS if rows is None else rows}).encode())
        return open_url

    def test_parses_free_tools_and_context(self):
        catalog=model_catalog.fetch_openrouter_catalog(opener=self.opener())
        self.assertEqual(catalog["x/free:free"],{"free":True,"tools":True,"context":32000})
        self.assertFalse(catalog["x/paid"]["free"])
        self.assertFalse(catalog["x/notools:free"]["tools"])
        self.assertFalse(catalog["x/nopricing:free"]["free"])
        self.assertEqual(self.calls,[("https://openrouter.ai/api/v1/models",10)])

    def test_result_is_cached_for_the_ttl(self):
        model_catalog.fetch_openrouter_catalog(opener=self.opener())
        model_catalog.fetch_openrouter_catalog(opener=self.opener())
        self.assertEqual(len(self.calls),1)

    def test_failure_returns_none_and_is_not_cached(self):
        self.assertIsNone(model_catalog.fetch_openrouter_catalog(opener=self.opener(fail=True)))
        self.assertIsNotNone(model_catalog.fetch_openrouter_catalog(opener=self.opener()))

    def test_malformed_payload_returns_none(self):
        self.assertIsNone(model_catalog.fetch_openrouter_catalog(opener=self.opener(rows=[{"no_id":1}])))

    def test_verify_models_handles_known_unknown_and_unavailable_catalog(self):
        catalog=model_catalog.fetch_openrouter_catalog(opener=self.opener())
        result=model_catalog.verify_models(["openrouter/x/free:free","openrouter/x/paid","openrouter/y/missing:free"],catalog)
        self.assertEqual(result["openrouter/x/free:free"],{"free":True,"tools":True,"context":32000})
        self.assertFalse(result["openrouter/x/paid"]["free"])
        self.assertEqual(result["openrouter/y/missing:free"],{"unknown":True})
        self.assertEqual(model_catalog.verify_models(["a"],None),{"a":{"unknown":True}})

    def test_no_real_network_when_an_opener_is_injected(self):
        with patch("agentforge.model_catalog.urlopen",side_effect=AssertionError("network")):
            self.assertIsNotNone(model_catalog.fetch_openrouter_catalog(opener=self.opener()))


if __name__=="__main__":unittest.main()
