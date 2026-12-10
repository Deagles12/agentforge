from html.parser import HTMLParser
from pathlib import Path
import unittest

ASSETS = Path(__file__).resolve().parents[1] / "agentforge" / "web_assets"

class Layout(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.ids = {}
        self.pages = []
        self.duplicates = []
    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        key = attr.get("id")
        if key:
            if key in self.ids:
                self.duplicates.append(key)
            self.ids[key] = (tag, [item[1] for item in self.stack])
        if "data-page" in attr:
            self.pages.append(attr["data-page"])
        if tag not in {"meta", "link", "input", "br", "hr", "img", "source", "wbr"}:
            self.stack.append((tag, key))
    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

class DashboardLayoutTests(unittest.TestCase):
    def setUp(self):
        self.layout = Layout()
        self.layout.feed((ASSETS / "index.html").read_text(encoding="utf8"))

    def test_swarm_configuration_has_single_coordinator_summary(self):
        self.assertFalse(self.layout.duplicates)
        self.assertIn("launch-board", self.layout.ids["default-coordinator"][1])
        self.assertNotIn("swarm-details", self.layout.ids["default-coordinator"][1])
        self.assertIn("swarm-details", self.layout.ids["worker-count"][1])
        self.assertNotIn("tp-slots", self.layout.ids)

    def test_operational_controls_stay_outside_diagnostic_disclosure(self):
        for name in ("compose", "agents", "swarm-details", "pause", "recent"):
            self.assertNotIn("overview-extra", self.layout.ids[name][1])
        self.assertIn("overview-extra", self.layout.ids["system"][1])

    def test_navigation_keeps_operational_views_without_analytics(self):
        self.assertEqual(self.layout.pages, ["overview", "agents", "tasks", "console", "history", "settings"])
        for name in ("usage", "overview-charts", "secondary-charts", "overview-metrics"):
            self.assertNotIn(name, self.layout.ids)
        app = (ASSETS / "js" / "app.js").read_text(encoding="utf8")
        for request in ("loadOverview(", "api('usage", "api('coordinator-usage"):
            self.assertNotIn(request, app)

    def test_first_screen_puts_setup_and_execution_in_two_work_areas(self):
        for control in ("compose", "swarm-config", "save-settings"):
            self.assertIn("launch-board", self.layout.ids[control][1])
        for control in ("top-panel", "run-state", "session"):
            self.assertIn("work-status", self.layout.ids[control][1])

    def test_task_and_start_precede_settings_even_with_disclosure_open(self):
        self.assertIn('compose', self.layout.ids['start'][1])
        self.assertIn('compose', self.layout.ids['default-coordinator'][1])
        self.assertIn('swarm-details', self.layout.ids['save-settings'][1])
        self.assertNotIn('work-status', self.layout.ids['native-mode'][1])
        keys = list(self.layout.ids)
        self.assertLess(keys.index('prompt'), keys.index('default-coordinator'))
        self.assertLess(keys.index('start'), keys.index('swarm-details'))
