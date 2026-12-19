from pathlib import Path
from html.parser import HTMLParser
import unittest

class ModelLayout(unittest.TestCase):
    def test_coordinator_uses_a_native_single_select(self):
        class Selects(HTMLParser):
            def __init__(self):
                super().__init__()
                self.controls = {}
            def handle_starttag(self, tag, attrs):
                a = dict(attrs)
                if tag == 'select' and 'id' in a:
                    self.controls[a['id']] = a
        parser = Selects()
        parser.feed(Path('agentforge/web_assets/index.html').read_text(encoding='utf-8'))
        for name in ('codex-model', 'claude-model', 'openrouter-model'):
            a = parser.controls[name]
            self.assertNotIn('size', a)
            self.assertNotIn('hidden', a)
            self.assertTrue(a.get('aria-labelledby'))

    def test_worker_model_picker_combines_auto_and_manual_in_one_control(self):
        src = Path('agentforge/web_assets/js/app.js').read_text(encoding='utf-8')
        self.assertIn("new Option('Автовибір', '')", src)
        self.assertIn("compactModelPicker(select,'Модель воркера '+(index+1))", src)
        self.assertNotIn("autoModel.type = 'button'", src)
        self.assertIn("select.addEventListener('change',()=>refresh())", src)
        self.assertIn("const shown = found.slice(0,40);", src)
        self.assertTrue("select.dispatchEvent(new Event('change',{bubbles:true}))" in src)

if __name__ == '__main__':
    unittest.main()
