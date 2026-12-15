"""Studio #229: one Coming up section with an always-visible projection chart."""
import unittest
from pathlib import Path

from core import backlog


def report(i, **values):
    row = {"id": i, "title": f"Report {i}", "status": "open", "priority": "normal", "blocked_by": [],
           "open_questions": 0, "area": f"Area {i}", "execution_requirements": [], "builder_lane": ""}
    row.update(values)
    return row


class Studio229ComingUpTests(unittest.TestCase):
    def test_studio_229_chart_uses_estimated_bars_without_duration_history(self):
        result = backlog.build([report(1)], [], {}, {"claude": 1, "codex": 0})
        bar = result["forecast"]["chart"]["lanes"][0]["bars"][0]
        self.assertTrue(bar["estimated"])
        self.assertEqual(result["forecast"]["order"][0]["minutes"], backlog.TYPICAL_MINUTES)

    def test_studio_229_full_lane_starts_projected_work_later(self):
        result = backlog.build([report(1, builder_lane="claude")], [], {}, {"claude": 0, "codex": 0})
        self.assertEqual(result["forecast"]["order"][0]["start_minutes"], backlog.TYPICAL_MINUTES)
        self.assertIsNotNone(result["forecast"]["chart"])

    def test_studio_229_dependency_order_marks_work_that_unblocks_another_build(self):
        rows = backlog.build([report(2, blocked_by=[1]), report(1)], [], {}, None)["forecast"]["order"]
        self.assertEqual([1, 2], [row["id"] for row in rows])
        self.assertTrue(rows[0]["critical"])

    def test_studio_229_coming_up_keeps_queue_details_without_a_second_section(self):
        row = report(1, status_label="In progress", priority="high",
                     execution_requirements=["dieter_connector"])
        item = backlog.build([row], [], {}, None)["forecast"]["order"][0]
        self.assertEqual((item["status"], item["runner"], item["needs"]),
                         ("In progress", "Codex on your PC", "Dieter access"))

        template = Path("apps/issues/templates/studio_now.html").read_text(encoding="utf-8")
        self.assertEqual(template.count('ui.section("Coming up")'), 1)
        self.assertNotIn('ui.section("Next up")', template)
        self.assertNotIn("Â·", template)


if __name__ == "__main__":
    unittest.main()
