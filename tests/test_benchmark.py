import csv
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentforge import benchmark
from agentforge.benchmark import Task, Scenario, aggregate, percentile, run_once, run_scenario, scenarios, summary_markdown, write_results


def row(**kw):
    base = {'mode': 'fixture', 'scenario': 's', 'workers': 1, 'status': 'ok', 'success': True, 'duration_s': 1.0, 'retries': 0}
    return {**base, **kw}


class AggregationTests(unittest.TestCase):
    def test_percentiles_skip_nulls(self):
        self.assertEqual(percentile([4, 1, 3, 2], .5), 2.5)
        self.assertAlmostEqual(percentile([1, 2, 3, 4, 5], .95), 4.8)
        self.assertEqual(percentile([None, 7], .5), 7)
        self.assertIsNone(percentile([None], .5))

    def test_small_n_note_and_blocked_counted_in_reliability(self):
        rows = [row(), row(status='failed', success=False), row(status='blocked', success=False, duration_s=None, retries=None)]
        (agg,) = aggregate(rows)
        self.assertEqual((agg['n'], agg['ok'], agg['failed'], agg['blocked']), (3, 1, 1, 1))
        self.assertAlmostEqual(agg['success_rate'], 1 / 3)
        self.assertIn('insufficient', agg['note'])
        self.assertEqual(agg['mean_retries'], 0)
        self.assertEqual(agg['p50_s'], 1.0)

    def test_unknown_stays_null_and_large_n_has_no_note(self):
        (agg,) = aggregate([row(duration_s=None, retries=None) for _ in range(5)])
        self.assertEqual((agg['p50_s'], agg['p95_s'], agg['mean_retries'], agg['note']), (None, None, None, ''))

    def test_markdown_separates_modes_and_never_claims_baseline(self):
        text = summary_markdown([row(), row(mode='live', scenario='l')])
        self.assertLess(text.index('Fixture runs'), text.index('Live runs'))
        self.assertIn('no model inference', text)
        self.assertIn('direct_baseline: not measured', text)

    def test_write_results_json_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            js, cs = write_results([row(service_peak_rss_mb=None, children_cpu_s=1.5, blocker='x')], Path(tmp) / 'out', 'fixture')
            data = json.loads(js.read_text())
            self.assertEqual((data['mode'], data['rows'][0]['mode'], len(data['summary'])), ('fixture', 'fixture', 1))
            with cs.open(newline='') as f:
                (r,) = list(csv.DictReader(f))
            self.assertEqual((r['mode'], r['service_peak_rss_mb'], r['children_cpu_s'], r['blocker']), ('fixture', '', '1.5', 'x'))
            self.assertIsNone(data['rows'][0]['service_peak_rss_mb'])

    def test_live_cap_budget_and_blocked_stop(self):
        calls = []

        def fake_run(scenario, **kw):
            calls.append(kw['repeat'])
            return row(mode='live', status='blocked', success=False, blocker='429')

        scenario = scenarios()['small_function']
        with patch.object(benchmark, 'run_once', fake_run):
            rows = run_scenario(scenario, mode='live', workers=1, repeats=5)
            self.assertEqual((calls, len(rows)), ([1], 1))  # blocked: stop, no hammering
            rows = run_scenario(scenario, mode='live', workers=1, repeats=5, deadline=time.monotonic() - 1)
            self.assertEqual((calls, rows[0]['status'], rows[0]['mode']), ([1], 'blocked', 'live'))
        with self.assertRaises(ValueError):
            run_scenario(scenario, mode='live', workers=2)


class FixtureRunTests(unittest.TestCase):
    def test_independent_three_workers_end_to_end(self):
        r = run_once(scenarios()['independent_3'], mode='fixture', workers=3, repeat=1, seed=0)
        self.assertEqual((r['status'], r['success'], r['mode'], r['workers']), ('ok', True, 'fixture', 3))
        self.assertEqual((r['accepted_rate'], r['integrated_rate'], r['fallback_rate'], r['retries']), (1, 1, 0, 0))
        self.assertIn('no', r['inference'])
        self.assertIsNone(r['models'])
        self.assertIsNone(r['input_tokens'])  # fixture workers report no usage: unknown is null, not 0
        self.assertIsNone(r['cost_usd'])
        self.assertIsNone(r['recovery_success'])
        for key in ('service_peak_rss_mb', 'service_cpu_s', 'children_peak_rss_mb', 'children_cpu_s'):
            self.assertIn(key, r)  # a number where measurable, otherwise None; never a fabricated 0
            self.assertTrue(r[key] is None or r[key] >= 0)

    def test_controlled_failure_recovers(self):
        r = run_once(scenarios()['controlled_worker_failure'], mode='fixture', workers=3, repeat=1, seed=0)
        self.assertEqual((r['status'], r['retries'], r['recovery_success'], r['fallback_rate']), ('ok', 1, 1.0, 0))

    def test_dependent_tasks_integrate_in_order(self):
        r = run_once(scenarios()['dependent_tasks'], mode='fixture', workers=3, repeat=1, seed=0)
        self.assertEqual((r['status'], r['integrated_rate']), ('ok', 1))

    def test_no_change_worker_is_failed_not_blocked(self):
        r = run_once(scenarios()['worker_exits_0_without_changes'], mode='fixture', workers=1, repeat=1, seed=0)
        self.assertEqual((r['status'], r['success'], r['fallback_rate'], r['accepted_rate']), ('failed', False, 1, 0))
        self.assertIn('invalid_result', r['blocker'])

    def test_quota_is_blocked_and_tokens_are_summed(self):
        quota = Task('q', 'do q thing', ['q.py'], lambda t: False, fake={'mode': 'quota'})
        r = run_once(Scenario('quota', lambda rng: {'a.txt': 'a'}, [quota]), mode='fixture', workers=1, repeat=1, seed=0)
        self.assertEqual((r['status'], r['success'], r['fallback_rate']), ('blocked', False, 1))
        self.assertIn('global_quota', r['blocker'])
        tok = Task('t', 'do t thing', ['t.py'], lambda t: (t / 't.py').exists(),
                   fake={'writes': {'t.py': 'x'}, 'tokens': {'input': 10, 'output': 5, 'cache': {'read': 7}}})
        r = run_once(Scenario('tok', lambda rng: {'a.txt': 'a'}, [tok]), mode='fixture', workers=1, repeat=1, seed=0)
        self.assertEqual((r['status'], r['input_tokens'], r['output_tokens'], r['cached_input_tokens']), ('ok', 17, 5, 7))
        self.assertIsNone(r['cache_creation_tokens'])


if __name__ == '__main__':
    unittest.main()
