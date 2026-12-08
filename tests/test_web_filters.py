import time
import unittest

from tests.test_web_monitoring import MonitoringBase


class FilterTests(MonitoringBase):
    def seed(self):
        store = self.dashboard.agent.store
        run = store.begin_run('R')
        self.one = store.add_task('One', 'x', run_id=run)
        self.two = store.add_task('Two', 'x', run_id=run)
        self.ids = {}
        for task, models in ((self.one, ['openrouter/a:free', 'openrouter/b:free']), (self.two, ['openrouter/a:free'])):
            for number, model in enumerate(models, 1):
                attempt = store.begin_attempt(task, model)
                self.ids[task, number] = attempt['attempt_id']
                store.log(task, 'INFO', f'work {task} #{number}')
                store.finish_attempt(attempt['attempt_id'], attempt['generation'], exit_code=0,
                                     usage={'input_tokens': 10 * number, 'output_tokens': 1, 'cost_usd': 0.5})
                time.sleep(0.02)
        return store

    def ids_of(self, path):
        status, rows = self.get(path)
        self.assertEqual(status, 200, rows)
        return sorted(r['id'] if 'id' in r and 'title' in r else r['task_id'] for r in rows)

    def test_tasks_attempt_filter(self):
        self.seed()
        self.assertEqual(self.ids_of('/api/tasks?attempt=2'), [self.one])
        self.assertEqual(self.ids_of('/api/tasks?attempt=1'), sorted([self.one, self.two]))
        self.assertEqual(self.ids_of(f'/api/tasks?attempt={self.ids[self.two, 1]}'), [self.two])
        self.assertEqual(self.ids_of('/api/tasks?attempt=9'), [])
        self.assertEqual(len(self.ids_of('/api/tasks')), 2)

    def test_events_attempt_and_model_filter(self):
        self.seed()
        rows = self.get(f'/api/events?attempt={self.ids[self.one, 2]}')[1]
        self.assertTrue(rows)
        self.assertEqual({r['task_id'] for r in rows}, {self.one})
        self.assertIn(f'work {self.one} #2', {r['message'] for r in rows})
        self.assertNotIn(f'work {self.one} #1', {r['message'] for r in rows})
        number = self.get(f'/api/events?attempt=1&task={self.two}')[1]
        self.assertEqual({r['task_id'] for r in number}, {self.two})
        self.assertEqual(self.get('/api/events?attempt=9')[1], [])
        both = self.get('/api/events?attempt=1&model=openrouter/b:free')[1]
        self.assertEqual({r['task_id'] for r in both} - {self.one}, set())

    def test_usage_by_task_and_attempt(self):
        self.seed()
        usage = self.get(f'/api/usage?task={self.one}')[1]
        self.assertEqual({r['model']: r['input_tokens'] for r in usage}, {'openrouter/a:free': 10, 'openrouter/b:free': 20})
        usage = self.get('/api/usage?attempt=1')[1]
        self.assertEqual(usage[0]['model'], 'openrouter/a:free')
        self.assertEqual((usage[0]['tasks'], usage[0]['input_tokens']), (2, 20))
        self.assertEqual(self.get('/api/usage?attempt=9')[1], [])
        self.assertTrue(all('reviewed' in r for r in self.get('/api/usage')[1]))

    def test_invalid_values_are_400(self):
        self.seed()
        for path in ('/api/tasks?attempt=abc', '/api/events?attempt=-1', '/api/usage?attempt=1;2',
                     '/api/tasks?model=' + 'x' * 161, '/api/history?coordinator=bogus', '/api/usage?task=' + 'x' * 65):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 400)

    def test_history_openrouter_coordinator_and_isolation_setting(self):
        store = self.seed()
        store.begin_run('Z', coordinator='openrouter')
        self.assertEqual([r['coordinator'] for r in self.get('/api/history?coordinator=openrouter')[1]], ['openrouter'])
        self.assertEqual(self.get('/api/setup')[1]['worker_isolation'], 'best_effort')
        base = dict(max_workers=2, retries=1, allowed_models=[])
        self.assertEqual(self.post('/api/settings', dict(base, worker_isolation='strict'))[0], 200)
        self.assertEqual(self.get('/api/setup')[1]['worker_isolation'], 'strict')
        self.assertEqual(self.post('/api/settings', dict(base, worker_isolation='sandbox'))[0], 400)
        self.assertEqual(self.get('/api/setup')[1]['worker_isolation'], 'strict')


if __name__ == '__main__':
    unittest.main()
