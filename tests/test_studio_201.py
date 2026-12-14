"""Studio #201: recent run sessions have no dead links and are visible to invited runners."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.trainer import invites, routes, sessions, strava
from database import Database, reset_current_user_id, set_current_user_id


class Studio201RecentSessionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-201.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.test", "Runner", "x", invites.RUNNER_ROLE)
        strava.Sync(self.db)._conn()
        self.token = set_current_user_id(self.user)
        self.saved_db = routes._state.get("db")
        routes.configure(self.db)
        self.app = FastAPI()
        self.app.include_router(routes.router)

    def tearDown(self):
        routes._state["db"] = self.saved_db
        reset_current_user_id(self.token)
        self.tmp.cleanup()

    def workout(self, source, external_id, start, title):
        self.db.connect().execute(
            "INSERT INTO trainer_imported_workouts "
            "(source, external_id, user_id, activity_type, workout_category, title, started_at, "
            "started_at_local, elapsed_time_seconds, moving_time_seconds, distance_meters) "
            "VALUES (?, ?, ?, 'Run', 'run', ?, '2026-12-12', ?, 1800, 1800, 5000)",
            (source, external_id, self.user, title, f"2026-12-12T{start}:00"),
        )
        self.db._commit()

    def test_studio_201_runner_log_shows_mixed_sources_without_dead_links(self):
        self.workout("strava", "12345", "06:00", "Strava run")
        self.workout("zepp", "zepp123", "08:00", "Zepp run")
        self.workout("dieter", "dieter-deadbeef", "10:00", "Hand-entered run")

        fake_sync = mock.Mock()
        fake_sync.status.return_value = {"pending": 0, "broken": "", "live": False,
                                         "history_count": 0, "history_done": False, "last_event": ""}
        fake_coros = mock.Mock()
        fake_coros.status.return_value = {"connected": False}
        with mock.patch.object(routes, "catch_up"), mock.patch.object(routes, "sync", return_value=fake_sync), \
                mock.patch.object(routes, "coros_client", return_value=fake_coros):
            page = TestClient(self.app).get("/apps/trainer/log")

        self.assertEqual(page.status_code, 200, page.text[:300])
        self.assertIn("Recent run sessions", page.text)
        self.assertIn('href="/apps/trainer/run/12345"', page.text)
        self.assertIn("Zepp run", page.text)
        self.assertIn("Hand-entered run", page.text)
        self.assertNotIn('href="/apps/trainer/run/zepp123"', page.text)
        self.assertNotIn('href="/apps/trainer/run/dieter-deadbeef"', page.text)

    def test_studio_201_session_view_links_only_supported_run_pages(self):
        run = {"source": "zepp", "external_id": "zepp123", "start": None, "end": None,
               "title": "Zepp run", "distance_m": 5000, "elapsed_s": 1800}
        self.assertIsNone(sessions.view([run])["runs"][0]["page_url"])


if __name__ == "__main__":
    unittest.main()
