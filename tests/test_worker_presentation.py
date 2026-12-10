from pathlib import Path
import re
import unittest

ASSETS = Path(__file__).resolve().parents[1] / 'agentforge' / 'web_assets'


class WorkerPresentationTests(unittest.TestCase):
    def test_yellow_accent_matches_brand_and_has_readable_primary_text(self):
        css = (ASSETS / 'app.css').read_text(encoding='utf-8')
        brand = (ASSETS / 'brand-mark.svg').read_text(encoding='utf-8')
        def token(name):
            return re.findall(r'--' + name + r':\s*(#[0-9a-f]{6})\b', css)[-1]
        accent = token('accent')
        self.assertIn(accent, brand)
        r, g, b = (int(accent[i:i+2], 16) for i in (1, 3, 5))
        self.assertGreaterEqual(g / r, .79)
        self.assertLess(b, g)
        def luminance(color):
            rgb = [int(color[i:i+2],16)/255 for i in (1,3,5)]
            rgb = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in rgb]
            return sum(v*w for v,w in zip(rgb,(.2126,.7152,.0722)))
        self.assertGreaterEqual((luminance(token('accent-strong'))+.05)/(luminance(token('accent-ink'))+.05), 4.5)

    def test_secondary_worker_fields_can_be_expanded_without_a_dropdown(self):
        source = (ASSETS / 'js' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('advanced.hidden = !open', source)
        self.assertIn("edit.setAttribute('aria-expanded',String(open))", source)
        self.assertIn("edit.setAttribute('aria-controls',advanced.id)", source)
        self.assertIn('Автовибір підбирає модель під завдання', source)
