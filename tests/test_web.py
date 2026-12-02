from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import socket
import json
import threading
import unittest
from unittest.mock import Mock, patch

from agentforge.web import Dashboard, handler


class ObservedServer(ThreadingHTTPServer):
    def __init__(self, *args):
        self.accepted = threading.Event()
        super().__init__(*args)

    def get_request(self):
        request = super().get_request()
        self.accepted.set()
        return request


class WebTests(unittest.TestCase):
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
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_assets_and_empty_state(self):
        for path, snippet in [("/", b"AgentForge"), ("/app.js", b"textContent"), ("/app.css", b"color-scheme")]:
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
