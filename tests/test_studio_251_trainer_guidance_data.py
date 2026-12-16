import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

from apps.trainer import guidance_data, plan, recovery
from database import Database, reset_current_user_id, set_current_user_id

MONDAY = date(2026, 11, 30)
TODAY = date(2026, 12, 6)  # Sunday: the whole week is due


class Studio251GuidanceDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "trainer.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.token = set_current_user_id(self.user)
        self.store = plan.PlanStore(self.db)
        self.db.connect().execute("""CREATE TABLE IF NOT EXISTS trainer_imported_workouts (id INTEGER PRIMARY KEY,
            source TEXT, external_id TEXT, user_id INTEGER, activity_type TEXT, title TEXT, started_at TEXT,
            distance_meters REAL, moving_time_seconds INTEGER)""")
        self.n = 0

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def runs(self, weeks_back, miles_each=10, count=4, source="coros"):
        monday = MONDAY - timedelta(weeks=weeks_back)
        for i in range(count):
            self.n += 1
            day = (monday + timedelta(days=i)).isoformat()
            self.db.connect().execute(
                "INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, title, started_at, "
                "distance_meters, moving_time_seconds) VALUES (?, ?, ?, 'Run', 'Run', ?, ?, 3600)",
                (source, str(self.n), self.user, day + "T13:00:00Z", miles_each * 1609.344))
        self.db.connect().commit()

    def steady(self, source="coros"):
        self.store.fill_week(MONDAY)
        for back in range(0, 5):
            self.runs(back, source=source)

    def checkin(self, read):
        recovery.ensure(self.db).execute(
            "INSERT INTO tr_recovery_checkins (user_id, asked_at, answered_at, answer, read) VALUES (?, ?, ?, 'x', ?)",
            (self.user, time.time(), time.time(), read))
        self.db._commit()

    def now(self):
        return guidance_data.current(self.db, self.user, today=TODAY, store=self.store)

    def test_steady_weeks_and_good_recovery_allow_a_small_step(self):
        self.steady()
        self.checkin("fresh")
        result = self.now()
        self.assertEqual("progress", result["decision"])
        self.assertTrue(result["requires_acceptance"])
        self.assertFalse(result["automatic_plan_change"])
        self.assertEqual(4, result["inputs"]["consistent_weeks"])

    def test_missing_recovery_feedback_is_flagged_and_never_progresses(self):
        self.steady()
        result = self.now()
        self.assertEqual("maintain", result["decision"])
        self.assertIn("recovery_feedback", result["missing"])

    def test_poor_recovery_is_conservative(self):
        self.steady()
        self.checkin("sore")
        self.assertEqual("modify", self.now()["decision"])

    def test_strava_only_evidence_never_supports_progress(self):
        self.steady(source="strava")
        self.checkin("fresh")
        result = self.now()
        self.assertEqual("maintain", result["decision"])
        self.assertIn("permitted_evidence", result["missing"])

    def test_interrupted_training_modifies(self):
        self.store.fill_week(MONDAY)
        self.checkin("fresh")
        self.runs(5)
        result = self.now()
        self.assertEqual("modify", result["decision"])

    def test_no_history_keeps_the_plan_with_low_confidence(self):
        result = self.now()
        self.assertEqual(("maintain", "low"), (result["decision"], result["confidence"]))
        self.assertIn("planned_sessions", result["missing"])

    def test_decision_history_saves_each_decision_once(self):
        self.steady()
        result = self.now()
        self.assertTrue(guidance_data.record(self.db, self.user, result))
        self.assertFalse(guidance_data.record(self.db, self.user, result))
        rows = guidance_data.history(self.db, self.user)
        self.assertEqual([result["decision_id"]], [r["decision_id"] for r in rows])


if __name__ == "__main__":
    unittest.main()
