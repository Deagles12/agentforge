from html.parser import HTMLParser
from pathlib import Path
import unittest

ASSET = Path(__file__).resolve().parents[1] / "agentforge" / "web_assets"


class DOM(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.nodes = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if 'id' in a:
            self.nodes[a['id']] = (tag, list(self.stack))
        if tag not in {'meta', 'link', 'input', 'img', 'br', 'hr'}:
            self.stack.append((tag, a.get('id')))

    def handle_endtag(self, tag):
        for i in reversed(range(len(self.stack))):
            if self.stack[i][0] == tag:
                self.stack[i:] = []
                break


class InterfacePolish(unittest.TestCase):
    def setUp(self):
        self.dom = DOM()
        self.dom.feed((ASSET / 'index.html').read_text(encoding='utf-8'))

    def test_primary_filters_are_visible_and_technical_filters_are_grouped(self):
        for scope, primary, names in (
            ('task', 'task-search', ('task-session', 'task-model', 'task-attempt')),
            ('event', 'event-search', ('event-task', 'event-session', 'event-model', 'event-attempt')),
        ):
            panel = ('details', scope+'-advanced')
            self.assertNotIn(panel, self.dom.nodes[primary][1])
            for name in names:
                self.assertIn(panel, self.dom.nodes[name][1])
            self.assertIn(scope+'-reset', self.dom.nodes)

    def test_settings_has_one_diagnostic_area(self):
        for control in ('open-workspace', 'diagnostics', 'health', 'system-components'):
            self.assertIn(('section', 'system'), self.dom.nodes[control][1])
        self.assertIn(('details', 'system-details'), self.dom.nodes['health'][1])

    def test_worker_shortcut_and_no_invisible_duplicate_feed(self):
        self.assertIn(('form', 'compose'), self.dom.nodes['worker-jump'][1])
        self.assertNotIn('overview-events', self.dom.nodes)
