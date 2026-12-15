"""The build system is its own Studio area (Studio #195): it waits for other build-system work, not for Assistant."""

import tempfile
import unittest
from pathlib import Path

import api
from apps.issues.store import Invalid, StudioStore
from database import Database
from apps.issues import connector
from apps.pipeline import pipeline_for_area, project_id_for_area, studio_area_options
from core.chat.claims import area_claims


class Studio195BuildSystemAreaTests(unittest.TestCase):
    def test_studio_195_build_system_is_its_own_area(self):
        build = pipeline_for_area("Build system")
        self.assertIsNotNone(build)
        self.assertIn("core/chat/", build.owned_paths)
        self.assertIn("Build system", studio_area_options())
        self.assertEqual("dieter", project_id_for_area("Build system"))

    def test_studio_195_build_system_claims_do_not_overlap_assistant(self):
        build, assistant = set(area_claims("Build system")), set(area_claims("Assistant / Planner"))
        self.assertTrue(build)
        self.assertFalse(build & assistant)

    def test_studio_195_requests_about_builds_default_to_build_system(self):
        self.assertEqual("Build system", connector._guess_area("PR tags on every build lane", {}))
        self.assertEqual("Build system", connector._guess_area("Smarter token rule", {"what": "Claude usage floor"}))
        self.assertEqual("Not sure", connector._guess_area("Paper plane recipe card", {"what": "rebuilds nothing"}))

    def test_studio_195_feedback_words_route_to_build_system(self):
        self.assertEqual("Build system", api.normalize_app_feedback_area("worker lanes and usage"))
        self.assertEqual("Build system", api.app_area_from_feedback_text("the claude usage reading is stale"))
        self.assertEqual("Build system", api.normalize_app_feedback_area("Build system"))
        self.assertNotEqual("Build system", api.app_area_from_feedback_text("my coworker liked the soup"))


class Studio195MoveReportTests(unittest.TestCase):
    def test_studio_195_a_report_moves_to_build_system_with_a_note(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db = Database(str(Path(folder) / "area.db"))
            db.init()
            cur = db.connect().execute("INSERT INTO app_feedback_reports (title, raw_feedback, user_id, area) "
                                       "VALUES ('Lanes', 'Test', 1, 'Assistant')")
            db._commit()
            studio = StudioStore(db)
            options = studio_area_options()
            self.assertEqual("Build system", studio.set_area(cur.lastrowid, "Build system", allowed=options))
            self.assertEqual("Build system", studio.report(cur.lastrowid)["area"])
            with self.assertRaises(Invalid):
                studio.set_area(cur.lastrowid, "Somewhere", allowed=options)
            with self.assertRaises(Invalid):
                studio.set_area(99999, "Build system", allowed=options)
            db.conn.close()


if __name__ == "__main__":
    unittest.main()
