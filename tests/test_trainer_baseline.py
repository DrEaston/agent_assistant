import os
import tempfile
import unittest
from datetime import date

from database import Database
from apps.trainer import baseline


class TrainerBaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        self.db.init()
        self.one = self.db.create_user("one@example.test", "One", "hash", "member")
        self.two = self.db.create_user("two@example.test", "Two", "hash", "member")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, user, external, day, source="coros", miles=5, hr=145, max_hr=180):
        self.db.add_trainer_imported_workout(
            source=source, external_id=external, user_id=user, activity_type="Run", workout_category="run",
            title="Synthetic run", started_at=day, distance_meters=miles * 1609.344,
            moving_time_seconds=2400, average_speed_mps=miles * 1609.344 / 2400,
            average_heartrate=hr, max_heartrate=max_hr,
        )

    def test_sparse_athlete_never_receives_defaults_or_another_athletes_facts(self):
        for n in range(5):
            self.add(self.one, f"one-{n}", f"2026-12-{n + 1:02d}", miles=8)
        self.add(self.two, "two-1", "2026-12-05", miles=2)

        ready = baseline.refresh(self.db, self.one, today=date(2026, 12, 10))
        sparse = baseline.refresh(self.db, self.two, today=date(2026, 12, 10))

        self.assertEqual(ready["usable_activity_count"], 5)
        self.assertTrue(ready["zones"])
        self.assertFalse(ready["missing_reason"])
        self.assertEqual(sparse["missing_reason"], "not enough history (1 of 5 usable activities)")
        self.assertEqual((sparse["zones"], sparse["speed_model"], sparse["plan_inputs"]), ({}, {}, {}))
        self.assertEqual(baseline.get(self.db, self.two)["history_from"], "2026-12-05")

    def test_only_allowed_sources_contribute_and_similar_times_do_not_cross_accounts(self):
        for n in range(5):
            day = f"2026-12-{n + 1:02d}"
            self.add(self.one, f"shared-{n}", day, source="coros")
            self.add(self.two, f"shared-{n}", day, source="strava")
        self.add(self.one, "unknown", "2026-12-06", source="future-provider", miles=100)

        first = baseline.refresh(self.db, self.one, today=date(2026, 12, 10))
        second = baseline.refresh(self.db, self.two, today=date(2026, 12, 10))

        self.assertEqual((first["usable_activity_count"], first["sources"]), (5, ["coros"]))
        self.assertEqual((second["usable_activity_count"], second["sources"]), (5, ["strava"]))
        self.assertNotEqual(first["user_id"], second["user_id"])


if __name__ == "__main__":
    unittest.main()
