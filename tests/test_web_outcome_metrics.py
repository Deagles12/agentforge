from http.client import HTTPConnection
from urllib.parse import quote

from agentforge.outcome_metrics import record
from tests.test_web_monitoring import MonitoringBase


class MetricsHTTPTests(MonitoringBase):
    def test_authenticated_route_validates_window_and_keeps_projects_separate(self):
        other, other_store = self.project("metrics-other")
        record(other_store,"r","codex","other",True)
        record(self.dashboard.agent.store,"r","codex","local",False)
        status, data = self.get("/api/metrics?hours=1&run=r")
        self.assertEqual(status,200)
        self.assertEqual(data["tool_call_success_rate"],0)
        status, data = self.get("/api/metrics?hours=1&run=r&project="+quote(str(other),safe=""))
        self.assertEqual(status,200)
        self.assertEqual(data["tool_call_success_rate"],1)
        for hours in ("0","nan","2161"):
            self.assertEqual(self.get("/api/metrics?hours="+hours)[0],400)
        conn = HTTPConnection("127.0.0.1",self.server.server_port,timeout=5)
        try:
            conn.request("GET","/api/metrics")
            response=conn.getresponse()
            self.assertIn(response.status,(401,403))
            response.read()
        finally:
            conn.close()
