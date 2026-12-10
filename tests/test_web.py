from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import socket
import json
import threading
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from agentforge.web import Dashboard, handler
from agentforge.db import Store
from agentforge.config import Settings
from agentforge.workspace import prepare_workspace
from tests.web_auth import auth, stream as stream_path


class ObservedServer(ThreadingHTTPServer):
    def __init__(self, *args):
        self.accepted = threading.Event()
        super().__init__(*args)

    def get_request(self):
        request = super().get_request()
        self.accepted.set()
        return request


class WebTests(unittest.TestCase):
    def test_native_gateway_rejects_browser_origin_and_missing_token(self):
        self.dashboard.native_token = 'fixture-secret'
        payload = json.dumps({'session':'a'*32,'coordinator':'codex','name':'agentforge_status','args':{}})
        self.assertEqual(self.request('POST','/api/native',payload,**{'Content-Type':'application/json'})[0],403)
        headers = {'Authorization':'Bearer fixture-secret','Content-Type':'application/json'}
        origin = f'http://127.0.0.1:{self.server.server_port}'
        self.assertEqual(self.request('POST','/api/native',payload,Origin=origin,**headers)[0],403)
        status,raw = self.request('POST','/api/native',payload,**headers)
        self.assertEqual(status,400)
        self.assertIn('agentforge_set_project',json.loads(raw)['error'])
    def test_native_review_can_resume_in_a_new_chat_in_the_same_project(self):
        gateway = self.dashboard.native
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stores = {root / name: Store(root / (name + '.sqlite')) for name in ('first', 'other')}
            self.dashboard.agent = Mock()
            with patch('agentforge.native.validate_workspace', side_effect=lambda path: path), patch(
                'agentforge.native.service', side_effect=lambda path: Mock(
                    workspace=path, store=stores[path], _thread=None, worktrees=path / 'worktrees'
                )
            ), patch('agentforge.native.project_settings'):
                first, followup, other = ('a'*32, 'b'*32, 'c'*32)
                def bind(session, project):
                    return gateway.call(session, 'codex', 'agentforge_set_project',
                                        {'path': str(root / project)})['run_id']

                run_id = bind(first, 'first')
                bind(followup, 'first')
                bind(other, 'other')
                store = stores[root / 'first']
                task_id = store.add_task('Worker result', 'Change a file', run_id=run_id)
                task = {'task_id': task_id}
                review = {**task, 'accepted': True, 'rework': False}
                with self.assertRaises(ValueError):
                    gateway.call(first, 'codex', 'agentforge_review', review)
                store.update_task(task_id, status='completed', model='test-model')
                with self.assertRaises(ValueError):
                    gateway.call(followup, 'codex', 'agentforge_review', review)
                gateway.close(first)

                history = gateway.call(followup, 'codex', 'agentforge_review_queue', {})
                self.assertEqual([row['id'] for row in history['tasks']], [task_id])
                result = gateway.call(followup, 'codex', 'agentforge_result', task)
                self.assertEqual(result['task']['run_id'], run_id)
                with self.assertRaises(ValueError):
                    gateway.call(other, 'codex', 'agentforge_review', review)
                gateway.call(followup, 'codex', 'agentforge_review', review)
                gateway.call(followup, 'codex', 'agentforge_integrated', task)
                self.assertEqual(store.model_stats()['test-model']['accepted'], 1)
                self.assertIsNotNone(store.task(task_id)['integrated_at'])
                self.assertEqual(gateway.call(followup, 'codex', 'agentforge_review_queue', {})['tasks'], [])

    def test_closing_native_chat_allows_running_worker_to_finish(self):
        gateway = self.dashboard.native
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'state.sqlite')
            run_id = store.begin_run('Native MCP session','openrouter')
            store.update_run(run_id,'running')
            task_id = store.add_task('Worker result','Report a result',run_id=run_id)
            store.update_task(task_id,status='running')
            store.set_control('queue','running')
            release = threading.Event()
            def complete_worker():
                release.wait(2)
                store.update_task(task_id,status='completed',model='test-model')
            scheduler = threading.Thread(target=complete_worker)
            agent = Mock(store=store, run_id=run_id, _thread=scheduler, stop_when_drained=False)
            session = 'a'*32
            gateway.sessions[session] = agent
            scheduler.start()
            try:
                gateway.close(session)
                self.assertTrue(agent.stop_when_drained)
                agent.stop.assert_not_called()
                self.assertIsNone(store.run_detail(run_id)['ended_at'])
            finally:
                release.set()
                scheduler.join()
            finished = threading.Event()
            for _ in range(40):
                if session not in gateway.sessions:
                    break
                finished.wait(.025)
            self.assertEqual(store.task(task_id)['status'],'completed')
            self.assertIsNotNone(store.run_detail(run_id)['ended_at'])

    def test_swarm_configuration_preserves_duplicate_slots_and_rejects_paid_models(self):
        with tempfile.TemporaryDirectory() as directory:
            root = prepare_workspace(Path(directory))
            dashboard = Dashboard(root)
            model = 'openrouter/example/worker:free'
            backup = 'openrouter/example/backup:free'
            data = dict(max_workers=3, retries=1, allowed_models=[], native_mode='swarm',
                        coordinator='openrouter', openrouter_model=model,
                        worker_models=[model, model, ''], worker_fallbacks=['', backup, ''],
                        worker_names=['First','Second',''], worker_roles=['Testing','',''])
            dashboard.configure(data)
            settings = Settings.load(root / '.agentforge' / 'settings.json')
            self.assertEqual(settings.worker_models, [model, model, ''])
            self.assertEqual(settings.worker_fallbacks, ['', backup, ''])
            self.assertEqual(settings.worker_roles, ['Testing','',''])
            self.assertEqual(settings.openrouter_model, model)
            self.assertEqual(settings.native_mode, 'swarm')
            for field, paid in [('openrouter_model', 'openrouter/example/paid'),
                                ('worker_models', ['openrouter/example/paid']),
                                ('worker_fallbacks', ['openrouter/example/paid'])]:
                with self.subTest(field=field), self.assertRaises(ValueError):
                    dashboard.configure({**data, field: paid})

    def test_openrouter_worker_consent_defaults_on_and_preserves_opt_out(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            self.assertTrue(Settings.load(path).openrouter_consent)
            path.write_text('{}', encoding='utf-8')
            self.assertTrue(Settings.load(path).openrouter_consent)
            Settings(openrouter_consent=False).save(path)
            self.assertFalse(Settings.load(path).openrouter_consent)

    def test_saved_openrouter_consent_allows_launch_without_checkbox(self):
        self.dashboard.agent = Mock()
        self.dashboard.agent.settings.openrouter_consent = True
        headers = {'Origin':f'http://127.0.0.1:{self.server.server_port}',
                   'X-AgentForge':'dashboard','Content-Type':'application/json'}
        with patch.object(self.dashboard,'start_run') as start:
            self.assertEqual(self.request('POST','/api/run',json.dumps({'task':'Example'}),**headers)[0],200)
            start.assert_called_once_with('Example')
            self.dashboard.agent.settings.openrouter_consent = False
            self.assertEqual(self.request('POST','/api/run',json.dumps({'task':'Example'}),**headers)[0],400)

    def test_history_filters_full_prompt_but_returns_only_preview_until_selected(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            prompt = 'x'*23993+'МАРКЕР'
            run_id = store.begin_run(prompt,'claude',requested_model='sonnet')
            store.update_run(run_id,'failed',ended_at=1,model='claude-model')
            store.begin_run('Other','codex')
            rows = store.history(10,0,query='маркер',state='failed',coordinator='claude')
            self.assertEqual([row['id'] for row in rows],[run_id])
            self.assertEqual(len(rows[0]['preview']),240)
            self.assertNotIn('prompt',rows[0])
            self.assertEqual(store.history(10,0,query='CLAUDE-MODEL')[0]['id'],run_id)
            status, body = self.request('GET','/api/run?run='+run_id)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)['prompt'],prompt)
            self.assertEqual(self.request('GET','/api/run?run=missing')[0],404)

    def setUp(self):
        self.dashboard = Dashboard()
        self.server = ObservedServer(("127.0.0.1", 0), handler(self.dashboard))
        self.loop = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.loop.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.loop.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, **headers):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=auth(self.dashboard, headers))
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_assets_and_empty_state(self):
        for path, snippet in [("/", b"AgentForge"), ("/app.js", b"textContent"), ("/js/topology.js", b"topologyWorkers"), ("/app.css", b"color-scheme")]:
            status, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(snippet, body)
        status, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["queue"], "unselected")
        self.assertEqual(self.request("GET", "/../../pyproject.toml")[0], 404)

    def test_idle_connection_does_not_block_status(self):
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=2):
            self.assertTrue(self.server.accepted.wait(2))
            self.assertEqual(self.request("GET", "/api/status")[0], 200)

    def test_http_disconnect_does_not_send_second_response(self):
        for write in ('headers','body'):
            with self.subTest(write=write):
                request = object.__new__(handler(self.dashboard))
                request.path = '/api/status'
                request.headers = auth(self.dashboard)
                request.origin_allowed = Mock(return_value=True)
                request.send_response = Mock()
                request.send_header = Mock()
                request.end_headers = Mock()
                request.wfile = Mock()
                failed_write = request.end_headers if write=='headers' else request.wfile.write
                failed_write.side_effect = ConnectionAbortedError(10053,'Client disconnected')
                request.do_GET()
                request.send_response.assert_called_once_with(200)
                self.assertTrue(request.close_connection)

    def test_http_reset_while_reading_request_ends_handler(self):
        request = object.__new__(handler(self.dashboard))
        request.rfile = Mock()
        request.rfile.readline.side_effect = ConnectionResetError(10054,'Client reset')
        request.handle()
        self.assertTrue(request.close_connection)

    def test_agent_inspector_reads_only_the_selected_execution_and_model(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            queued = store.add_task('Unassigned','Task')
            selected = store.add_task('Selected','Task')
            other = store.add_task('Other','Task')
            store.update_task(selected,status='failed',model='openrouter/one:free')
            store.update_task(other,status='completed',model='openrouter/two:free')
            read = lambda path: json.loads(self.request('GET',path)[1])
            self.assertEqual({item['id'] for item in read('/api/tasks?executions=1')},{selected,other})
            self.assertEqual([item['id'] for item in read('/api/tasks?model=openrouter%2Fone%3Afree')],[selected])
            events = read('/api/events?task='+selected)
            self.assertTrue(events and all(event['task_id']==selected for event in events))
            self.assertNotIn(queued,{item['id'] for item in read('/api/tasks?executions=1')})

    def test_overview_returns_worker_usage_while_task_is_running(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            run_id = store.begin_run('Live metrics')
            self.dashboard.run.id = run_id
            task = store.add_task('Worker','Fixture',run_id=run_id)
            store.update_task(task,status='running',model='openrouter/fixture:free')
            store.record_usage({'input_tokens':9},task_id=task,provider='openrouter',model='openrouter/fixture:free')
            data = json.loads(self.request('GET','/api/overview')[1])
            self.assertEqual(data['totals']['input_tokens'],9)
            self.assertEqual(data['usage_series'][0]['task_id'],task)
            self.assertIsNone(data['totals']['output_tokens'])
            events = json.loads(self.request('GET','/api/events?task='+task)[1])
            self.assertTrue(any(event['type']=='usage.snapshot' for event in events))

    def test_open_sse_receives_new_usage_and_reconnect_does_not_replay_it(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            run_id = store.begin_run('Live run','claude')
            cursor = store.event_cursor()
            client = HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
            try:
                client.request('GET',stream_path(self.dashboard,f'/api/stream?after={cursor}'),headers=auth(self.dashboard))
                stream = client.getresponse()
                self.assertEqual(stream.status,200)
                for _ in range(3):
                    stream.fp.readline()
                store.record_usage({'input_tokens':7},run_id=run_id,provider='claude')
                self.assertEqual(stream.fp.readline(),f'id: {cursor+1}\n'.encode())
                event = json.loads(stream.fp.readline()[6:])
                self.assertEqual(event['type'],'usage.snapshot')
                store.record_usage({'input_tokens':7},run_id=run_id,provider='claude')
                self.assertEqual(json.loads(self.request('GET',f'/api/events?after={event["id"]}')[1]),[])
            finally:
                client.close()

    def test_foreign_host_origin_and_missing_header_are_rejected(self):
        self.dashboard.control = Mock()
        self.assertEqual(self.request("GET", "/api/status", Host="other.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/start")[0], 403)
        self.assertEqual(self.request("POST", "/api/start", Origin="http://other.example", **{"X-AgentForge":"dashboard"})[0], 403)
        self.dashboard.control.assert_not_called()

    def test_queue_controls_and_task_log_endpoint(self):
        agent = Mock()
        self.dashboard.agent = agent
        agent.store.logs.return_value = [{"level":"INFO", "message":"Worker finished", "at":1}]
        origin = f"http://127.0.0.1:{self.server.server_port}"
        for action in ("start", "pause", "stop"):
            self.assertEqual(self.request("POST", "/api/" + action, Origin=origin, **{"X-AgentForge":"dashboard"})[0], 200)
            getattr(agent, action).assert_called_once_with()
        status, body = self.request("GET", "/api/logs?task=job1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)[0]["message"], "Worker finished")
        agent.store.logs.assert_called_once_with("job1", limit=80)


    def test_run_uses_server_workspace_and_requires_consent(self):
        headers = {"X-AgentForge": "dashboard", "Content-Type": "application/json"}
        origin = f"http://127.0.0.1:{self.server.server_port}"
        with patch.object(self.dashboard, "start_run") as start:
            payload = json.dumps({"task": "Example", "project": "D:/unrelated"})
            self.assertEqual(self.request("POST", "/api/run", payload, Origin=origin, **headers)[0], 400)
            start.assert_not_called()
            payload = json.dumps({"task": "Example", "approved": True, "project": "D:/unrelated"})
            self.assertEqual(self.request("POST", "/api/run", payload, Origin=origin, **headers)[0], 200)
            start.assert_called_once_with("Example")

    def test_dashboard_run_uses_persisted_coordinator_and_worker_slots(self):
        headers = {'X-AgentForge':'dashboard','Content-Type':'application/json',
                   'Origin':f'http://127.0.0.1:{self.server.server_port}'}
        with tempfile.TemporaryDirectory() as directory:
            root = prepare_workspace(Path(directory))
            self.dashboard.project = root
            self.dashboard.agent = Dashboard(root).agent
            model = 'openrouter/example/worker:free'
            configuration = dict(max_workers=2,retries=1,allowed_models=[],coordinator='claude',
                                 worker_models=[model,model],
                                 coordinator_options=dict(model='sonnet',effort='high',auth='api'))
            code, _ = self.request('POST','/api/settings',json.dumps(configuration),**headers)
            self.assertEqual(code,200)
            with patch.object(self.dashboard.run,'start') as runner:
                launch = dict(task='Example',configured=True,coordinator='codex',max_workers=5)
                code, _ = self.request('POST','/api/run',json.dumps(launch),**headers)
                self.assertEqual(code,400)
                runner.assert_not_called()
                launch['api_approved'] = True
                code, body = self.request('POST','/api/run',json.dumps(launch),**headers)
                self.assertEqual(code,200,body)
                _, task, provider, options = runner.call_args.args
                self.assertEqual((task,provider,options.model,options.effort,options.auth),
                                 ('Example','claude','sonnet','high','api'))
                self.assertEqual(self.dashboard.agent.settings.max_workers,2)
                self.assertEqual(self.dashboard.agent.settings.worker_models,(model,model))

    def test_run_accepts_claude_and_rejects_unknown_coordinators(self):
        headers = {'X-AgentForge':'dashboard','Content-Type':'application/json',
                   'Origin':f'http://127.0.0.1:{self.server.server_port}'}
        with patch.object(self.dashboard,'start_run') as start:
            data = {'task':'Example','approved':True,'coordinator':'unknown'}
            self.assertEqual(self.request('POST','/api/run',json.dumps(data),**headers)[0],400)
            start.assert_not_called()
            data['coordinator'] = 'claude'
            self.assertEqual(self.request('POST','/api/run',json.dumps(data),**headers)[0],200)
            start.assert_called_once_with('Example','claude')

    def test_anthropic_api_run_requires_separate_consent(self):
        headers = {'X-AgentForge':'dashboard','Content-Type':'application/json',
                   'Origin':f'http://127.0.0.1:{self.server.server_port}'}
        data = {'task':'Example','approved':True,'coordinator':'claude','options':{'auth':'api'}}
        with patch.object(self.dashboard,'start_run') as start:
            self.assertEqual(self.request('POST','/api/run',json.dumps(data),**headers)[0],400)
            start.assert_not_called()
            data['options']['api_approved'] = True
            self.assertEqual(self.request('POST','/api/run',json.dumps(data),**headers)[0],200)
            self.assertEqual(start.call_args.args[2].auth,'api')

    def test_sse_replays_only_events_after_last_id(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            first = store.begin_run('Recorded')
            earlier = store.event_cursor()
            store.emit('mcp','mcp.tool','Replay me',run_id=first)
            conn = HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
            try:
                conn.request('GET',stream_path(self.dashboard,'/api/stream?after=0'),headers=auth(self.dashboard,{'Last-Event-ID':str(earlier)}))
                response = conn.getresponse()
                self.assertEqual(response.status,200)
                self.assertEqual(response.getheader('Content-Type'),'text/event-stream; charset=utf-8')
                self.assertEqual(response.fp.readline(),b'retry: 1500\n')
                self.assertEqual(response.fp.readline(),b': connected\n')
                self.assertEqual(response.fp.readline(),b'\n')
                self.assertEqual(response.fp.readline(),f'id: {earlier+1}\n'.encode())
                data = json.loads(response.fp.readline()[6:])
                self.assertEqual(data['run_id'],first)
                self.assertEqual(data['message'],'Replay me')
            finally:
                conn.close()

    def test_overview_uses_selected_run_and_preserves_unknown_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            self.dashboard.agent = Mock(store=store)
            first = store.begin_run('First')
            store.update_run(first,'completed',ended_at=30,usage={'input_tokens':17,'output_tokens':3})
            task = store.add_task('Recorded worker','Task',run_id=first)
            store.update_task(task,status='completed',model='openrouter/fixture:free',input_tokens=8,cost_usd=0)
            store.record_review(task,accepted=True,rework=False)
            second = store.begin_run('Second')
            for title in ('First active','Second active','Third active'):
                assigned = store.add_task(title,'Task',run_id=second)
                store.update_task(assigned,status='running')
            self.assertEqual(len(store.dashboard_state(0)[1]),3)
            read = lambda path: json.loads(self.request('GET',path)[1])
            self.assertEqual(read('/api/overview')['totals']['total'],0)
            self.dashboard.run.id = second
            current = read('/api/overview')
            self.assertEqual(current['totals']['running'],3)
            self.assertIsNone(current['totals']['cost_usd'])
            self.assertEqual(current['workers'],[])
            all_time = read('/api/overview?period=all')
            self.assertEqual(all_time['totals']['accepted'],1)
            self.assertEqual(all_time['totals']['cost_usd'],0)
            self.assertIsNone(all_time['workers'][0]['output_tokens'])
            self.assertEqual(all_time['codex_totals']['input_tokens'],17)
            self.assertEqual(self.request('GET','/api/overview?period=invalid')[0],400)
