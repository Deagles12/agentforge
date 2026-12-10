import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "agentforge" / "web_assets"


class IconMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.icons = set()
        self.buttons = {}
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if icon := attrs.get("data-icon"):
            self.icons.add(icon)
        if tag == "button" and "id" in attrs:
            self.buttons[attrs["id"]] = attrs


class DashboardIcons(unittest.TestCase):
    def test_every_static_icon_exists_in_vendored_lucide(self):
        page = IconMarkup((ROOT / "index.html").read_text(encoding="utf-8"))
        icons = (ROOT / "js" / "icons.js").read_text(encoding="utf-8")
        names = set(re.findall(r'^\s*"([^"]+)":', icons, re.M))
        workflow_controls = {
            "overview", "activity", "settings", "folder", "launch", "stop",
            "retry", "worker", "coordinator", "model", "save", "plus", "copy",
        }
        self.assertEqual(workflow_controls - page.icons, set())
        self.assertEqual(page.icons - names, set())
        self.assertIn("lucide", (ROOT / "LUCIDE-LICENSE.txt").read_text(encoding="utf-8").lower())

    def test_icon_only_controls_have_readable_labels(self):
        page = IconMarkup((ROOT / "index.html").read_text(encoding="utf-8"))
        for control in ("catalog-reload", "copy-command", "fullscreen", "copy", "export", "history-reload", "history-copy"):
            attrs = page.buttons[control]
            self.assertTrue(attrs.get("aria-label"), control)
            self.assertEqual(attrs.get("aria-label"), attrs.get("data-tooltip"), control)


if __name__ == "__main__":
    unittest.main()
