import tempfile
import unittest
from pathlib import Path

from agentforge.db import Store
from agentforge.routing import recommend_route, route_evidence


class AddDependencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 's.sqlite3')

    def test_same_run_dependency_is_added(self):
        a, b = self.store.add_task('a', 'p', run_id='r'), self.store.add_task('b', 'p', run_id='r')
        self.store.add_dependency(b, a)
        self.assertEqual(self.store.task(b)['dependencies'], [a])

    def test_cross_run_dependency_is_refused(self):
        a, b = self.store.add_task('a', 'p', run_id='r1'), self.store.add_task('b', 'p', run_id='r2')
        with self.assertRaisesRegex(ValueError, 'cross-session'):
            self.store.add_dependency(b, a)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM dependencies').fetchone()[0], 0)

    def test_unknown_self_and_cycle_are_refused(self):
        a, b = self.store.add_task('a', 'p'), self.store.add_task('b', 'p', depends_on=None)
        self.store.add_dependency(b, a)
        for child, parent, text in ((a, 'nope', 'existing'), (a, a, 'distinct'), (a, b, 'cycle')):
            with self.assertRaisesRegex(ValueError, text):
                self.store.add_dependency(child, parent)


class SegmentEvidenceTests(unittest.TestCase):
    ROW = {'reviewed': 20, 'accepted_rate': 1.0, 'segment_samples': 6, 'segment_rate': 0.5}

    def test_segment_counts_win_when_the_segment_has_enough_samples(self):
        evidence = route_evidence({**self.ROW, 'source': 'segment'})
        self.assertEqual(evidence, {'accepted_rate': 0.5, 'samples': 6})
        route = recommend_route('add a helper', independent=True, complexity='low', risk='low', **evidence)
        self.assertEqual(route['route'], 'codex')

    def test_global_counts_are_the_fallback(self):
        for source in ('global-prior', 'trial'):
            evidence = route_evidence({**self.ROW, 'source': source})
            self.assertEqual(evidence, {'accepted_rate': 1.0, 'samples': 20})
        self.assertEqual(recommend_route('add a helper', independent=True, complexity='low', risk='low', **evidence)['route'], 'worker')

    def test_sparse_segment_falls_back_to_trial_on_its_own_count(self):
        evidence = route_evidence({**self.ROW, 'source': 'segment', 'segment_samples': 2})
        self.assertEqual(recommend_route('add a helper', independent=True, complexity='low', risk='low', **evidence)['route'], 'trial')


if __name__ == '__main__':
    unittest.main()
