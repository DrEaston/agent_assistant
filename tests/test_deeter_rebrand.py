"""Studio #264: the visible product name is Deeter; URLs and code names are unchanged."""
import importlib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class DeeterNameTests(unittest.TestCase):
    def test_studio_264_app_titles_say_deeter(self):
        for app in ("kitchen", "music", "assistant", "issues", "trainer", "academy", "launcher"):
            m = importlib.import_module(f"apps.{app}.manifest")
            manifest = getattr(m, "MANIFEST", None) or getattr(m, "APP", None)
            if manifest:
                self.assertNotIn("Dieter", str(manifest.get("title", "")))

    def test_studio_264_page_templates_have_no_visible_dieter(self):
        import re
        for p in list((ROOT / "templates").glob("*.html")) + list((ROOT / "apps").glob("*/templates/*.html")):
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\bDieter\b(?![A-Za-z_])", text), p.name)

    def test_studio_264_code_and_domain_names_unchanged(self):
        self.assertTrue((ROOT / "core/ui/static/dieter.css").exists())
        self.assertTrue((ROOT / "docs/deeter_rebrand_plan.md").exists())


if __name__ == "__main__":
    unittest.main()
