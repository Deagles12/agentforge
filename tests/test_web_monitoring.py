import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agentforge import projects, web
from agentforge.config import Settings
from agentforge.db import Store
from agentforge.web import Dashboard, handler
from agentforge.workspace import prepare_workspace
from tests.web_auth import auth, stream


class MonitoringBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        registry = patch('agentforge.projects.registry_file', lambda: self.tmp / 'reg' / 'projects.json')
        registry.start()
        self.addCleanup(registry.stop)
        self.root = prepare_workspace(self.tmp / 'ws')
        self.dashboard = Dashboard(self.root)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler(self.dashboard))
        loop = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        loop.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(loop.join)
        self.addCleanup(self.server.shutdown)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'

    def project(self, name, register=True):
        root = self.tmp / name
        store = Store(root / '.agentforge' / 'state.sqlite3')
        (root / '.git').mkdir()
        if register:
            projects.register(root)
        return root.resolve(), store

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=auth(self.dashboard, headers))
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def get(self, path):
        status, body = self.request('GET', path)
        return status, json.loads(body)

    def post(self, path, data):
        headers = {'Origin': self.origin, 'X-AgentForge': 'dashboard', 'Content-Type': 'application/json'}
        status, body = self.request('POST', path, json.dumps(data), headers)
        return status, json.loads(body)


def failing_task(store, title='T', *, attempts=2, status='retry_wait', **fields):
    task = store.add_task(title, 'x')
    for number in range(attempts):
        attempt = store.begin_attempt(task, f'openrouter/m{number}:free', harness='opencode' if number else 'openai-compatible')
        store.finish_attempt(attempt['attempt_id'], attempt['generation'], exit_code=1, category='transient', error='boom')
    generation = store.task(task)['generation']
    if status == 'retry_wait':
        store.mark_retry_wait(task, generation, next_retry_at=time.time() + 60, category='transient', error='boom')
    else:
        store.mark_recovery_exhausted(task, generation, 'exhausted: boom', 'transient')
    return task


class ProjectsTests(MonitoringBase):
    def test_listing_contains_workspace_and_registered_projects_only(self):
        other, store = self.project('other')
        stray, _ = self.project('stray', register=False)
        store.add_task('Busy', 'x')
        store.update_task(store.tasks()[0]['id'], status='running')
        status, rows = self.get('/api/projects')
        self.assertEqual(status, 200)
        roots = {row['root']: row for row in rows}
        self.assertEqual(set(roots), {str(self.root), str(other)})
        self.assertTrue(roots[str(self.root)]['active'])
        self.assertEqual((roots[str(other)]['tasks_active'], roots[str(other)]['name']), (1, 'other'))
        self.assertIsNotNone(roots[str(other)]['last_seen'])
        self.assertFalse(roots[str(other)]['active'])
        self.assertNotIn(str(stray), roots)

    def test_listing_stays_fast_with_many_dead_entries(self):
        reg = self.tmp / 'reg' / 'projects.json'
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text(json.dumps([str(self.tmp / f'dead{i}') for i in range(50)]))
        started = time.time()
        status, rows = self.get('/api/projects')
        self.assertEqual(status, 200)
        self.assertLess(time.time() - started, 2)
        self.assertEqual([r['root'] for r in rows], [str(self.root)])

    def test_unknown_project_is_rejected_for_every_read_endpoint(self):
        stray, _ = self.project('stray', register=False)
        for bad in (str(stray), str(self.tmp), str(self.tmp / 'ws' / '..' / 'stray'), '..', 'C:/Windows'):
            for path in ('status', 'tasks', 'task?id=x', 'events', 'stream', 'history', 'runs', 'run?run=x',
                         'usage', 'overview', 'logs', 'coordinator-usage'):
                with self.subTest(project=bad, path=path):
                    joiner = '&' if '?' in path else '?'
                    status, body = self.get(f'/api/{path}{joiner}project=' + bad.replace('\\', '/'))
                    self.assertEqual((status, body['error']), (400, 'Unknown project'))

    def test_registered_project_without_state_is_not_opened(self):
        empty = self.tmp / 'empty'
        empty.mkdir()
        projects.register(empty)
        self.assertEqual(self.get('/api/status?project=' + str(empty.resolve()))[0], 400)
        self.assertFalse((empty / '.agentforge').exists())

    def test_project_param_isolates_stores(self):
        other, store = self.project('other')
        self.dashboard.agent.store.add_task('Main task', 'x')
        store.add_task('Other task', 'x')
        titles = lambda path: [t['title'] for t in self.get(path)[1]]
        self.assertEqual(titles('/api/tasks'), ['Main task'])
        self.assertEqual(titles(f'/api/tasks?project={other}'), ['Other task'])
        self.assertEqual(titles(f'/api/tasks?project={self.root}'), ['Main task'])
        status = self.get(f'/api/status?project={other}')[1]
        self.assertEqual((status['project'], [t['title'] for t in status['tasks']], status['run']['state']),
                         (str(other), ['Other task'], 'idle'))
        self.assertEqual(self.get(f'/api/overview?project={other}')[1]['totals']['total'], 0)
        self.assertEqual(self.get(f'/api/overview?project={other}&period=all')[1]['totals']['total'], 1)
        main_logs = [row['message'] for row in self.get('/api/logs')[1]]
        other_logs = [row['message'] for row in self.get(f'/api/logs?project={other}')[1]]
        self.assertEqual((main_logs, other_logs), (['Task queued'], ['Task queued']))
        self.assertEqual(len(self.get('/api/events')[1]), len(self.dashboard.agent.store.events()))
        self.assertLessEqual(len(self.dashboard.stores), web.STORE_CACHE)


class TaskFieldTests(MonitoringBase):
    def test_cold_project_rows_carry_recovery_fields_and_use_project_policy(self):
        other, store = self.project('other')
        Settings(recovery={'max_attempts': 5}).save(other / '.agentforge' / 'settings.json')
        task = failing_task(store)
        row = self.get(f'/api/tasks?project={other}')[1][0]
        self.assertEqual((row['attempt'], row['attempts_remaining'], row['harness']), (2, 3, 'opencode'))
        self.assertEqual((row['owner'], row['error_category'], row['generation']), ('worker', 'transient', 2))
        self.assertGreater(row['next_retry_at'], time.time())
        self.assertEqual(row['recovery']['status'], 'retry_wait')
        self.assertFalse(row['recovery']['fallback_allowed'])
        status = self.get(f'/api/status?project={other}')[1]
        self.assertEqual([a['id'] for a in status['agents']], [task])
        self.assertEqual(status['agents'][0]['recovery']['attempts_remaining'], 3)
        self.assertEqual(status['active'], 1)
        detail = self.get(f'/api/task?id={task}&project={other}')[1]
        self.assertEqual([a['number'] for a in detail['attempts']], [1, 2])
        self.assertEqual(detail['attempts'][0]['harness'], 'openai-compatible')
        for key in ('model', 'started_at', 'ended_at', 'exit_code', 'category', 'error', 'next_retry_at', 'usage'):
            self.assertIn(key, detail['attempts'][0])
        self.assertEqual((detail['acceptance'], detail['project']), ({}, str(other)))
        self.assertEqual(detail['recovery']['attempts'], detail['attempts'])

    def test_exhausted_task_is_a_fallback_candidate_and_counted(self):
        store = self.dashboard.agent.store
        task = failing_task(store, status='exhausted', attempts=4)
        row = self.get('/api/tasks')[1][0]
        self.assertEqual((row['status'], row['owner'], row['attempts_remaining']), ('recovery_exhausted', 'coordinator', 0))
        self.assertTrue(row['recovery']['fallback_allowed'])
        self.assertEqual(row['fallback_reason'], 'exhausted: boom')
        totals = self.get('/api/overview?period=all')[1]['totals']
        self.assertEqual((totals['recovery_exhausted'], totals['failed'], totals['retry_wait']), (1, 1, 0))
        self.assertEqual([t['id'] for t in self.get('/api/tasks?state=exhausted')[1]], [task])

    def test_attempts_restart_from_attempt_floor_after_retry(self):
        other, store = self.project('other')
        task = failing_task(store, status='exhausted', attempts=3)
        self.assertEqual(self.post('/api/task', {'id': task, 'action': 'retry', 'project': str(other)}), (200, {'id': task}))
        row = self.get(f'/api/tasks?project={other}')[1][0]
        self.assertEqual((row['status'], row['attempt'], row['attempts_remaining']), ('queued', 0, 4))

    def test_filters(self):
        store = self.dashboard.agent.store
        run_a, run_b = store.begin_run('A'), store.begin_run('B')
        one = store.add_task('Alpha parser', 'x', run_id=run_a)
        two = store.add_task('Beta', 'x', run_id=run_b)
        three = store.add_task('Gamma', 'x', run_id=run_b)
        store.update_task(one, status='running', model='openrouter/one:free')
        store.update_task(two, status='failed', model='openrouter/two:free')
        store.update_task(three, status='retry_wait', model='openrouter/two:free')
        ids = lambda path: sorted(t['id'] for t in self.get(path)[1])
        self.assertEqual(ids(f'/api/tasks?session={run_b}'), sorted([two, three]))
        self.assertEqual(ids('/api/tasks?model=openrouter/one:free'), [one])
        self.assertEqual(ids('/api/tasks?state=retrying'), [three])
        self.assertEqual(ids(f'/api/tasks?task={two[2:7]}'), [two])
        self.assertEqual(ids('/api/tasks?q=parser'), [one])
        self.assertEqual(ids(f'/api/tasks?session={run_b}&state=failed'), [two])
        events = self.get('/api/events?model=openrouter/one:free&limit=200')[1]
        self.assertTrue(events and {e['task_id'] for e in events} == {one})
        self.assertEqual({e['task_id'] for e in self.get(f'/api/events?task_id={two}')[1]}, {two})
        self.assertTrue(all(e['run_id'] == run_b for e in self.get(f'/api/events?run_id={run_b}')[1]))
        runs = lambda path: [r['id'] for r in self.get(path)[1]]
        self.assertEqual(runs(f'/api/history?run_id={run_a}'), [run_a])
        self.assertEqual(runs(f'/api/history?task_id={three}'), [run_b])
        self.assertEqual(runs('/api/history?model=openrouter/one:free'), [run_a])


class ActionTests(MonitoringBase):
    def test_cancel_retry_wait_and_blocked_through_post(self):
        other, store = self.project('other')
        waiting = failing_task(store)
        parent = store.add_task('Parent', 'x')
        child = store.add_task('Child', 'x', depends_on=[parent])
        store.update_task(parent, status='failed')
        store.block_dependents()
        self.assertEqual(store.task(child)['status'], 'blocked')
        for task in (waiting, child):
            self.assertEqual(self.post('/api/task', {'id': task, 'action': 'cancel', 'project': str(other)}), (200, {'id': task}))
            row = store.task(task)
            self.assertEqual((row['status'], row['next_retry_at'], row['owner']), ('cancelled', None, 'worker'))
        self.assertEqual(self.post('/api/task', {'id': parent, 'action': 'cancel', 'project': str(other)})[0], 400)
        self.assertEqual(self.post('/api/task/action', {'id': 'nope', 'action': 'cancel', 'project': str(other)})[0], 400)

    def test_cancel_running_uses_live_agent_or_flags_cold_store(self):
        other, store = self.project('other')
        cold = store.add_task('Cold', 'x')
        store.update_task(cold, status='running')
        self.assertEqual(self.post('/api/task', {'id': cold, 'action': 'cancel', 'project': str(other)})[0], 200)
        self.assertEqual(store.task(cold)['cancel_requested'], 1)
        agent = self.dashboard.agent
        task = agent.store.add_task('Live', 'x')
        agent.store.update_task(task, status='running')
        with patch.object(agent, 'cancel_task', wraps=agent.cancel_task) as cancel:
            self.assertEqual(self.post('/api/task', {'id': task, 'action': 'cancel'}), (200, {'id': task}))
            cancel.assert_called_once_with(task)
        self.assertEqual(agent.store.task(task)['cancel_requested'], 1)

    def test_retry_keeps_the_task_id_for_every_dead_state(self):
        other, store = self.project('other')
        for status in ('failed', 'validation_failed', 'cancelled', 'recovery_exhausted'):
            with self.subTest(status=status):
                task = store.add_task(status, 'x')
                store.update_task(task, status=status)
                self.assertEqual(self.post('/api/task', {'id': task, 'action': 'retry', 'project': str(other)}), (200, {'id': task}))
                self.assertEqual(store.task(task)['status'], 'queued')
        running = store.add_task('Running', 'x')
        store.update_task(running, status='running')
        self.assertEqual(self.post('/api/task', {'id': running, 'action': 'retry', 'project': str(other)})[0], 400)
        self.assertEqual(self.post('/api/task', {'id': running, 'action': 'cancel', 'project': str(self.tmp)})[0], 400)


class StreamTests(MonitoringBase):
    def open(self, path, **headers):
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('GET', stream(self.dashboard, path) if path.startswith('/api/stream') else path, headers=auth(self.dashboard, headers))
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.addCleanup(conn.close)
        return conn, response

    @staticmethod
    def read(response, count):
        ids, comments = [], []
        while len(ids) < count:
            line = response.fp.readline().decode()
            if line.startswith('id: '):
                ids.append(int(line[4:]))
            elif line.startswith(':'):
                comments.append(line.strip())
        return ids, comments

    def test_reconnect_resumes_without_duplicates_or_gaps(self):
        store = self.dashboard.agent.store
        start = store.event_cursor()
        for n in range(5):
            store.emit('mcp', 'mcp.tool', f'one {n}')
        conn, response = self.open(f'/api/stream?after={start}')
        first, _ = self.read(response, 3)
        conn.close()
        store.emit('mcp', 'mcp.tool', 'between connects')
        store.emit('mcp', 'mcp.tool', 'between connects 2')
        conn, response = self.open(f'/api/stream?after={start}', **{'Last-Event-ID': str(first[-1])})
        second, _ = self.read(response, 4)
        everything = first + second
        self.assertEqual(everything, list(range(start + 1, start + 8)))
        self.assertTrue(all(i > first[-1] for i in second))
        store.emit('mcp', 'mcp.tool', 'live')
        self.assertEqual(self.read(response, 1)[0], [start + 8])

    def test_connect_with_cursor_at_head_sends_only_newer_rows_and_heartbeats(self):
        store = self.dashboard.agent.store
        store.emit('mcp', 'mcp.tool', 'old')
        head = store.event_cursor()
        with patch.object(web, 'HEARTBEAT_SECONDS', 0.05):
            _, response = self.open(f'/api/stream?after={head}')
            store.emit('mcp', 'mcp.tool', 'new')
            ids, comments = self.read(response, 1)
            self.assertEqual(ids, [head + 1])
            line = b''
            while b'heartbeat' not in line:
                line = response.fp.readline()

    def test_stream_is_per_project(self):
        other, store = self.project('other')
        main_head = self.dashboard.agent.store.event_cursor()
        _, response = self.open(f'/api/stream?after=0&project={other}')
        ids, _ = self.read(response, store.event_cursor())
        self.assertEqual(ids, list(range(1, store.event_cursor() + 1)))
        self.dashboard.agent.store.emit('mcp', 'mcp.tool', 'main only')
        store.emit('mcp', 'mcp.tool', 'other')
        self.assertEqual(self.read(response, 1)[0], [store.event_cursor()])
        self.assertGreater(self.dashboard.agent.store.event_cursor(), main_head)


class ConfigureTests(MonitoringBase):
    base = dict(max_workers=2, retries=1, allowed_models=[])

    def test_setup_returns_effective_recovery_limit_and_harness_choices(self):
        self.dashboard.agent.settings = Settings(retries=1, recovery={'max_attempts': 7},
                                                 worker_harnesses=('openrouter-direct',))
        code, setup = self.get('/api/setup')
        self.assertEqual(code, 200)
        self.assertEqual((setup['retries'],setup['recovery_max_attempts']), (1,7))
        self.assertEqual(setup['worker_harnesses'], ['openrouter-direct'])
        self.assertIn('opencode', setup['available_harnesses'])

    def test_review_and_integration_require_a_completed_task(self):
        store = self.dashboard.agent.store
        task_id = store.add_task('Fixture', 'Fixture')
        self.assertEqual(self.post('/api/task/action', {'id':task_id,'action':'accept'})[0], 400)
        with store.connect() as db:
            db.execute("UPDATE tasks SET status='completed' WHERE id=?", (task_id,))
        self.assertEqual(self.post('/api/task/action', {'id':task_id,'action':'integrate'})[0], 400)
        self.assertEqual(self.post('/api/task/action', {'id':task_id,'action':'accept'})[0], 200)
        self.assertIsNone(store.task(task_id)['integrated_at'])
        self.assertEqual(self.post('/api/task/action', {'id':task_id,'action':'integrate'})[0], 200)
        self.assertIsNotNone(store.task(task_id)['integrated_at'])
        self.assertEqual(self.post('/api/task/action', {'id':task_id,'action':'rework'})[0], 400)

    def test_omitted_fields_are_preserved_and_present_ones_saved(self):
        file = self.root / '.agentforge' / 'settings.json'
        Settings(worker_harnesses=('openrouter-direct',), openai_base_url='http://127.0.0.1:1/v1',
                 worker_limits={'max_iterations': 5}, recovery={'max_attempts': 6}).save(file)
        self.dashboard.agent.settings = Settings.load(file)
        self.assertEqual(self.post('/api/settings', self.base)[0], 200)
        kept = Settings.load(file)
        self.assertEqual((list(kept.worker_harnesses), kept.openai_base_url, kept.worker_limits, kept.recovery),
                         (['openrouter-direct'], 'http://127.0.0.1:1/v1', {'max_iterations': 5}, {'max_attempts': 6}))
        update = dict(self.base, worker_harnesses=['opencode'], worker_limits={'max_tool_calls': 9},
                      recovery={'max_attempts': 2}, openai_base_url='')
        self.assertEqual(self.post('/api/settings', update)[0], 200)
        saved = Settings.load(file)
        self.assertEqual((list(saved.worker_harnesses), saved.worker_limits, saved.openai_base_url),
                         (['opencode'], {'max_tool_calls': 9}, ''))
        self.assertEqual(saved.recovery['max_attempts'], 2)
        self.assertEqual(self.dashboard.agent.policy.max_attempts, 2)

    def test_invalid_values_are_rejected_without_saving(self):
        file = self.root / '.agentforge' / 'settings.json'
        before = file.read_text() if file.exists() else None
        for field, value in [('worker_harnesses', ['nope']), ('worker_harnesses', 'opencode'), ('openai_base_url', 'file:///x'),
                             ('worker_limits', {'max_iterations': 0}), ('worker_limits', {'bogus': 1}), ('worker_limits', []),
                             ('recovery', {'max_attempts': 0}), ('recovery', {'max_attempts': 'x'}), ('recovery', 5)]:
            with self.subTest(field=field, value=value):
                self.assertEqual(self.post('/api/settings', dict(self.base, **{field: value}))[0], 400)
        self.assertEqual(file.read_text() if file.exists() else None, before)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 's.sqlite3')

    def insert(self, table, task_id, at, count=1):
        with self.store.connect() as db:
            for n in range(count):
                if table == 'events':
                    db.execute("INSERT INTO events(task_id,at,source,level,type,message) VALUES(?,?,'worker','info','t','m')", (task_id, at))
                else:
                    db.execute('INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)', (task_id or '', at, 'INFO', 'm'))

    def count(self, table, task_id):
        with self.store.connect() as db:
            return db.execute(f'SELECT COUNT(*) FROM {table} WHERE task_id IS ?', (task_id,)).fetchone()[0]

    def tasks(self):
        store = self.store
        active, unreviewed, reviewed, failed = (store.add_task(n, 'x') for n in ('a', 'u', 'r', 'f'))
        store.update_task(active, status='running')
        store.update_task(unreviewed, status='completed')
        store.update_task(reviewed, status='completed')
        store.record_review(reviewed, accepted=True, rework=False)
        store.update_task(failed, status='failed')
        return active, unreviewed, reviewed, failed

    def test_age_limit_spares_active_and_unreviewed_tasks(self):
        active, unreviewed, reviewed, failed = self.tasks()
        old = time.time() - 40 * 86400
        for table in ('events', 'logs'):
            for task in (active, unreviewed, reviewed, failed, None):
                self.insert(table, task, old, 3)
        with self.store.connect() as db:
            fresh = db.execute('SELECT COUNT(*) FROM events WHERE task_id=? AND at>?', (failed, old + 1)).fetchone()[0]
        removed = self.store.prune()
        self.assertGreater(removed['events'], 0)
        for table in ('events', 'logs'):
            self.assertGreaterEqual(self.count(table, active), 3)
            self.assertGreaterEqual(self.count(table, unreviewed), 3)
        self.assertEqual(self.count('events', None), 0)
        self.assertEqual(self.count('events', failed), fresh)
        self.assertGreater(fresh, 0)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=? AND at<?', (failed, old + 1)).fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=? AND at<?', (reviewed, old + 1)).fetchone()[0], 0)

    def test_count_cap_removes_oldest_first(self):
        active, _, _, failed = self.tasks()
        now = time.time()
        self.insert('events', failed, now, 20)
        self.insert('events', active, now, 5)
        with self.store.connect() as db:
            total = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            newest = db.execute('SELECT MAX(id) FROM events').fetchone()[0]
            protected = db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (active,)).fetchone()[0]
        self.store.prune(max_events=10, max_logs=10)
        with self.store.connect() as db:
            left = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        self.assertLess(left, total)
        self.assertLessEqual(left - protected, 10)
        self.assertEqual(self.store.event_cursor(), newest)
        self.assertEqual(self.store.row_counts()['events'], left)

    def test_prune_is_noop_when_within_limits(self):
        self.tasks()
        before = self.store.row_counts()
        self.assertEqual(self.store.prune(), {'events': 0, 'logs': 0, 'usage_samples': 0})
        self.assertEqual(self.store.row_counts(), before)


if __name__ == '__main__':
    unittest.main()
