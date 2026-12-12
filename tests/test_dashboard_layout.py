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
        self.execution_pages = []
        self.duplicates = []
        self.attrs = {}
    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        key = attr.get("id")
        if key:
            if key in self.ids:
                self.duplicates.append(key)
            self.ids[key] = (tag, [item[1] for item in self.stack])
            self.attrs[key] = attr
        if "data-page" in attr:
            self.pages.append(attr["data-page"])
        if "data-execution-page" in attr:
            self.execution_pages.append(attr["data-execution-page"])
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
        self.assertIn("swarm-config", self.layout.ids["worker-count"][1])
        self.assertNotIn("tp-slots", self.layout.ids)

    def test_operational_controls_stay_outside_diagnostic_disclosure(self):
        for name in ("compose", "agents", "swarm-config", "pause"):
            self.assertNotIn("overview-extra", self.layout.ids[name][1])
        self.assertIn("settings", self.layout.ids["system"][1])

    def test_primary_navigation_has_exactly_three_sections(self):
        self.assertEqual(self.layout.pages, ["overview", "execution", "settings"])
        self.assertEqual(self.layout.execution_pages, [])
        for name in ("tasks", "agents", "console", "history"):
            self.assertIn(name, self.layout.ids)
        for name in ("usage", "overview-charts", "secondary-charts", "execution-menu"):
            self.assertNotIn(name, self.layout.ids)
        app = (ASSETS / "js" / "app.js").read_text(encoding="utf8")
        for request in ("loadOverview(", "api('usage", "api('coordinator-usage"):
            self.assertNotIn(request, app)

    def test_first_screen_puts_setup_and_execution_in_two_work_areas(self):
        for control in ("compose", "default-coordinator", "provider-choices"):
            self.assertIn("launch-board", self.layout.ids[control][1])
        for control in ("top-panel", "run-state", "session"):
            self.assertIn("work-status", self.layout.ids[control][1])

    def test_task_and_start_precede_visible_settings(self):
        self.assertIn('compose', self.layout.ids['start'][1])
        self.assertIn('compose', self.layout.ids['default-coordinator'][1])
        self.assertIn('swarm-config', self.layout.ids['save-settings'][1])
        self.assertNotIn('work-status', self.layout.ids['native-mode'][1])
        keys = list(self.layout.ids)
        self.assertLess(keys.index('prompt'), keys.index('default-coordinator'))
        self.assertLess(keys.index('start'), keys.index('swarm-config'))

    def test_worker_configuration_is_inline_and_execution_details_use_dialogs(self):
        self.assertEqual(self.layout.ids['swarm-config'][0], 'section')
        self.assertIn('launch-board', self.layout.ids['swarm-config'][1])
        self.assertEqual(self.layout.attrs['worker-jump']['aria-controls'], 'swarm-config')
        for name in ('agent-inspector', 'history'):
            self.assertEqual(self.layout.ids[name][0], 'dialog')
        self.assertEqual(self.layout.ids['swarm-profile'][0], 'select')
        self.assertIn('profile-editor', self.layout.ids['profile-name'][1])
        self.assertIn('updateModelPicker(select,', (ASSETS / 'js' / 'app.js').read_text(encoding='utf8'))
        self.assertNotIn('hidden', self.layout.attrs['swarm-config'])
        self.assertNotIn('close-worker-config', self.layout.ids)

    def test_run_controls_are_available_on_every_page(self):
        for name in ('pause', 'stop', 'toolbar-state', 'toolbar-model', 'toolbar-time'):
            self.assertIn('session-toolbar', self.layout.ids[name][1])
            self.assertNotIn('launch-board', self.layout.ids[name][1])
            self.assertNotIn('work-status', self.layout.ids[name][1])

    def test_launch_controls_live_with_prompt_and_settings_remain_separate(self):
        for name in ('provider-choices','effort-choices','mode-choices','codex-model','claude-model'):
            self.assertIn('compose', self.layout.ids[name][1])
        for name in ('worker-model-slots','swarm-profile'):
            self.assertIn('swarm-config', self.layout.ids[name][1])
        for name in ('console','tasks'):
            self.assertIn('desk', self.layout.ids[name][1])
