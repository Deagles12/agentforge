import json
import os
import subprocess
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

from agentforge import web
from tests.test_web_monitoring import MonitoringBase
from tests.web_auth import auth, stream


class TokenTests(MonitoringBase):
    def setUp(self):
        super().setUp()
        short = patch.object(web, 'STREAM_SECONDS', 0.3)  # streams end quickly so the temp DB can be removed
        short.start()
        self.addCleanup(short.stop)

    def raw(self, path, headers=None):
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('GET', path, headers=headers or {})
        return conn.getresponse()

    def test_api_gets_need_the_token(self):
        for path in ('/api/status', '/api/setup', '/api/tasks', '/api/logs', '/api/task?id=x', '/api/events', '/api/usage',
                     '/api/stream', '/api/diagnostics'):
            with self.subTest(path=path):
                self.assertEqual(self.raw(path).status, 401)
                self.assertEqual(self.raw(path, {'X-AgentForge-Token': 'wrong'}).status, 401)
                self.assertEqual(self.raw(path, {'X-AgentForge-Token': self.dashboard.web_token[:-1]}).status, 401)
        self.assertEqual(self.raw('/api/status', auth(self.dashboard)).status, 200)

    def test_static_assets_stay_public_and_index_carries_the_token(self):
        self.assertEqual(self.raw('/app.css').status, 200)
        response = self.raw('/')
        page = response.read().decode()
        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
        self.assertIn(f'content="{self.dashboard.web_token}"', page)
        self.assertNotIn('__AF_', page)
        self.assertNotIn(self.dashboard.web_token.encode(), self.raw('/js/app.js').read())

    def test_brand_mark_is_shared_by_the_header_and_favicon(self):
        page = self.raw('/').read().decode()
        self.assertIn('<title>AgentForge</title>', page)
        self.assertIn('rel="icon" type="image/svg+xml" href="/brand-mark.svg"', page)
        self.assertIn('src="/brand-mark.svg"', page)
        response = self.raw('/brand-mark.svg')
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader('Content-Type').startswith('image/svg+xml'))
        self.assertIn(b'viewBox="0 0 32 32"', response.read())

    def test_stream_ticket_works_only_for_the_stream(self):
        ticket = self.dashboard.stream_token
        self.assertNotEqual(ticket, self.dashboard.web_token)
        self.assertEqual(self.raw('/api/status?token=' + ticket).status, 401)
        self.assertEqual(self.raw('/api/stream?after=0&token=bad').status, 401)
        response = self.raw(stream(self.dashboard, '/api/stream?after=0'))
        self.assertEqual(response.status, 200)
        response.read()

    def test_sse_resume_with_ticket_and_last_event_id(self):
        store = self.dashboard.agent.store
        store.begin_run('Recorded')
        earlier = store.event_cursor()
        store.emit('mcp', 'mcp.tool', 'Replay me')
        response = self.raw(stream(self.dashboard, '/api/stream?after=0'), {'Last-Event-ID': str(earlier)})
        self.assertEqual(response.status, 200)
        for _ in range(3):
            response.fp.readline()
        self.assertEqual(response.fp.readline(), f'id: {earlier + 1}\n'.encode())

    def test_token_is_not_traced(self):
        with patch('agentforge.web.trace') as trace:
            self.raw(stream(self.dashboard, '/api/stream?after=0')).read()
            self.raw('/api/status', auth(self.dashboard)).read()
            self.raw('/api/status').read()
        text = repr(trace.call_args_list)
        self.assertIn('http.response', text)
        self.assertNotIn(self.dashboard.web_token, text)
        self.assertNotIn(self.dashboard.stream_token, text)

    def test_posts_keep_their_own_guards(self):
        status, _ = self.post('/api/run/queue', {'action': 'pause'})
        self.assertNotEqual(status, 401)


@unittest.skipUnless(os.name == 'nt', 'console launch is Windows-only')
class LaunchTests(MonitoringBase):
    def launch(self, data=None, key='sk-or-secret-key'):
        with patch('agentforge.web.subprocess.Popen') as popen, patch('agentforge.web.read_key', return_value=key):
            popen.return_value.poll.return_value = None
            status, body = self.post('/api/openrouter/launch', data if data is not None else {})
        return status, body, popen

    def consent(self, allowed=True):
        settings = self.dashboard.agent.settings
        settings.openrouter_consent, settings.openrouter_model = allowed, 'openrouter/x/y:free'
        settings.save(self.root / '.agentforge' / 'settings.json')
        self.addCleanup(patch('agentforge.policy.default_path', return_value=self.root).start().stop)

    def test_launches_in_new_console_without_the_key(self):
        self.consent()
        status, body, popen = self.launch()
        self.assertEqual(status, 200, body)
        command, kwargs = popen.call_args.args[0], popen.call_args.kwargs
        self.assertEqual(command[1:5], ['-m', 'agentforge.cli', 'openrouter-chat', '--project'])
        self.assertEqual(command[5], str(self.root))
        self.assertNotIn('sk-or-secret-key', ' '.join(command))
        self.assertNotIn('env', kwargs)
        self.assertFalse(kwargs.get('shell'))
        self.assertEqual(kwargs['creationflags'], subprocess.CREATE_NEW_CONSOLE)
        self.assertEqual(self.launch()[0], 400)  # the first console is still open

    def test_launch_uses_selected_model_without_saving_it_as_default(self):
        self.consent()
        settings = self.dashboard.agent.settings
        settings.openrouter_model = ''
        settings.save(self.root / '.agentforge' / 'settings.json')
        model = 'openrouter/google/example:free'
        status, body, popen = self.launch({'model':model})
        self.assertEqual(status, 200, body)
        self.assertEqual(popen.call_args.args[0][-1], model)
        self.assertEqual(settings.openrouter_model, '')
        self.assertEqual(json.loads((self.root / '.agentforge' / 'settings.json').read_text())['openrouter_model'], '')

    def test_invalid_model_cannot_start_or_fall_back_to_the_saved_model(self):
        self.consent()
        for model in ['', 'openrouter/google/example', 'openrouter/x/y:free --port 1', ['openrouter/x/y:free']]:
            with self.subTest(model=model):
                status, _, popen = self.launch({'model':model})
                self.assertEqual(status, 400)
                popen.assert_not_called()

    def test_refuses_without_consent_unknown_project_or_key(self):
        self.consent(False)
        status, body, popen = self.launch()
        self.assertEqual(status, 400)
        self.assertIn('disabled in global settings', body['error'])
        popen.assert_not_called()
        self.consent()
        status, body, popen = self.launch({'project': str(self.tmp)})
        self.assertEqual((status, body['error']), (400, 'Unknown project'))
        status, body, popen = self.launch(key='')
        self.assertEqual(status, 400)
        popen.assert_not_called()

    def test_needs_the_dashboard_headers(self):
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('POST', '/api/openrouter/launch', body='{}', headers={'Content-Type': 'application/json'})
        self.assertEqual(conn.getresponse().status, 403)


if __name__ == '__main__':
    unittest.main()
