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
        self.assertIn("swarm-details", self.layout.ids["tp-coordinator"][1])
        self.assertNotIn("tp-slots", self.layout.ids)

    def test_operational_controls_stay_outside_diagnostic_disclosure(self):
        for name in ("compose", "agents", "swarm-details", "pause", "recent"):
            self.assertNotIn("overview-extra", self.layout.ids[name][1])
        for name in ("system", "overview-charts", "overview-metrics", "secondary-charts"):
            self.assertIn("overview-extra", self.layout.ids[name][1])

    def test_navigation_preserves_all_seven_views(self):
        self.assertEqual(self.layout.pages, ["overview", "agents", "tasks", "console", "usage", "history", "settings"])
