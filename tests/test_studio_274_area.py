"""Regression coverage for Studio #274's build-system area identity."""

import tempfile
import unittest
from pathlib import Path

from core.chat.builds import Builds
from core.studio_areas import area_lock_key
from database import Database
from apps.issues import connector


LONG_AREA = "Build system (Studio, builds, lanes, workers, usage, deploys)"
TRUNCATED_AREA = LONG_AREA[:60]


class Studio274AreaTests(unittest.TestCase):
    def test_studio_274_connector_offers_the_short_area_value(self):
        tool = connector.tools().tools["studio_request_change"]
        hint = tool.params["area"]["description"]
        self.assertIn("Build system, or Not sure", hint)
        self.assertNotIn("Build system (Studio", hint)

    def test_studio_274_long_and_clean_areas_share_one_lock(self):
        self.assertEqual(area_lock_key(LONG_AREA), area_lock_key("Build system"))
        builds = Builds.__new__(Builds)
        builds.running = lambda user_id: [{"id": 7, "chat_id": 2}]
        builds.claim_blockers = lambda user_id, claims: []
        builds._row = lambda build_id: {"id": build_id, "report_id": 217, "area": TRUNCATED_AREA}
        self.assertTrue(builds._must_wait(1, 3, "Build system"))

    def test_studio_274_writes_and_existing_rows_use_clean_area(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db = Database(str(Path(folder) / "studio.db"))
            db.init()
            report_id = db.add_app_feedback_report(
                title="Build request", area=LONG_AREA, page_url="", page_title="",
                reporter_name="Agent", reporter_email="", raw_feedback="Test")
            self.assertEqual(db.connect().execute(
                "SELECT area FROM app_feedback_reports WHERE id = ?", (report_id,)).fetchone()[0], "Build system")

            db.connect().execute("UPDATE app_feedback_reports SET area = ? WHERE id = ?", (TRUNCATED_AREA, report_id))
            db.connect().commit()
            db.init()
            self.assertEqual(db.connect().execute(
                "SELECT area FROM app_feedback_reports WHERE id = ?", (report_id,)).fetchone()[0], "Build system")


if __name__ == "__main__":
    unittest.main()
