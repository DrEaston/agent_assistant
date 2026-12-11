"""Studio #157 regression coverage for bounded, evidence-labelled Trainer baselines."""

import os
import tempfile
import unittest
from datetime import date

from apps.trainer import baseline
from database import Database


class Studio157TrainerBaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(os.path.join(self.tmp.name, "trainer.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.test", "Runner", "x", "member")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, external_id, day, category="run", miles=5, max_hr=180, source="coros"):
        self.db.add_trainer_imported_workout(
            source=source, external_id=external_id, user_id=self.user,
            activity_type="Run" if category.startswith("run") else "Ride", workout_category=category,
            title="Synthetic workout", started_at=day, distance_meters=miles * 1609.344,
            moving_time_seconds=2400, average_heartrate=None if max_hr is None else 145,
            max_heartrate=max_hr,
        )

    def test_studio_157_mixed_week_counts_only_runs_and_bounds_the_snapshot(self):
        for n in range(4):
            self.add(f"run-{n}", f"2026-12-0{n + 1}")
        self.add("ride", "2026-12-05", category="bike", miles=40)
        self.add("future-run", "2026-12-20", miles=100)

        facts = baseline.refresh(self.db, self.user, today=date(2026, 12, 10))

        self.assertEqual(facts["usable_activity_count"], 5)
        self.assertEqual(facts["history_to"], "2026-12-05")
        self.assertEqual(facts["plan_inputs"]["average_weekly_run_miles"], 5.0)
        self.assertEqual(facts["plan_inputs"]["longest_run_miles"], 5.0)
        evidence = facts["plan_inputs"]["evidence"]["running_mileage"]
        self.assertEqual((evidence["source"], evidence["run_count"], evidence["enough"]),
                         ("allowed_run_activities", 4, False))
        self.assertEqual((evidence["from"], evidence["to"]), ("2026-11-13", "2026-12-10"))

    def test_studio_157_rides_only_never_become_running_plan_inputs(self):
        for n in range(5):
            self.add(f"ride-{n}", f"2026-12-0{n + 1}", category="bike", miles=20)

        facts = baseline.refresh(self.db, self.user, today=date(2026, 12, 10))

        self.assertEqual(facts["plan_inputs"]["average_weekly_run_miles"], 0.0)
        self.assertEqual(facts["plan_inputs"]["longest_run_miles"], 0.0)
        self.assertFalse(facts["plan_inputs"]["evidence"]["running_mileage"]["enough"])

    def test_studio_157_missing_heart_rate_labels_the_zone_fallback(self):
        for n in range(5):
            self.add(f"no-hr-{n}", f"2026-12-0{n + 1}", max_hr=None)

        facts = baseline.refresh(self.db, self.user, today=date(2026, 12, 10))

        self.assertEqual(facts["zones"]["max_hr"], 190)
        self.assertEqual(facts["zones"]["source"], "estimated_default")
        self.assertTrue(facts["zones"]["estimated"])
        self.assertEqual(facts["zones"]["recorded_maxima"], 0)
        self.assertEqual(facts["zones"]["as_of"], "2026-12-10")


if __name__ == "__main__":
    unittest.main()
