import unittest

from agentforge.routing import recommend_route, rank_models


class EconomicRoutingTests(unittest.TestCase):
    def test_deterministic_work_uses_script(self):
        self.assertEqual(recommend_route("Run the existing unit tests")['route'], "script")

    def test_high_risk_work_stays_with_codex(self):
        result=recommend_route("Design a database migration and change authentication", independent=True)
        self.assertEqual(result['route'], "codex")

    def test_bounded_work_waits_for_quality_history_before_automatic_routing(self):
        result=recommend_route("Add a pure helper with one unit test", independent=True, complexity="low", risk="low")
        self.assertEqual(result['route'], "trial")
        seasoned=recommend_route("Add a pure helper with one unit test", independent=True, complexity="low", risk="low", accepted_rate=0.9, samples=5)
        self.assertEqual(seasoned['route'], "worker")

    def test_model_ranking_uses_observed_acceptance_and_tokens(self):
        models=[{"id":"free-a","free":True},{"id":"free-b","free":True},{"id":"paid","free":False}]
        stats={"free-a":{"accepted":3,"reviewed":5,"tokens":1000},"free-b":{"accepted":4,"reviewed":5,"tokens":900}}
        self.assertEqual(rank_models(models,stats)[0]['id'],"free-b")
        self.assertNotIn("paid",[m['id'] for m in rank_models(models,stats)])


if __name__=="__main__":unittest.main()
