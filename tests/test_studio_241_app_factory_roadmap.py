"""Regression coverage for Studio #241's scoped app-factory roadmap."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "app_factory_roadmap.md"


class Studio241AppFactoryRoadmapTests(unittest.TestCase):
    def test_studio_241_keeps_factory_opportunistic_and_covers_required_boundaries(self):
        text = PLAN.read_text(encoding="utf-8")
        lowered = text.lower()

        for required in (
            "#236",
            "#239",
            "#240",
            "apps/registry.py",
            "tenant-isolation",
            "data lifecycle",
            "mcp surface and permissions",
            "parallelize only disjoint claimed files",
            "private pr preview",
            "mobile packaging",
            "rollback",
            "correction-to-evaluation",
        ):
            self.assertIn(required.lower(), lowered)

        self.assertIn("no bookmark-manager pilot", lowered)
        self.assertIn("not a standalone build program", lowered)
        self.assertIn("do not file implementation work from this roadmap alone", lowered)
        self.assertIn("generated code is held to the same tests as handwritten code", lowered)
        self.assertIn("no public release", lowered)

    def test_studio_241_phases_require_real_apps_and_human_decisions(self):
        text = PLAN.read_text(encoding="utf-8")

        for phase in ("`observe`", "`extract`", "`scaffold`", "`validate`", "`package_if_needed`", "`learn`"):
            self.assertIn(phase, text)

        self.assertIn("A generator must never silently register, deploy or grant itself capabilities.", text)
        self.assertIn("A stage advances only inside an approved real-app report", text)
        self.assertIn("Studio #241 should not remain as a standing implementation queue.", text)


if __name__ == "__main__":
    unittest.main()
