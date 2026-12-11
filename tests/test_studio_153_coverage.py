import os
import tempfile
import unittest

from apps.trainer.activity_history import ActivityHistory
from database import Database


class Studio153CoverageTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = Database(self.path)
        self.db.init()
        self.history = ActivityHistory(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def add(self, source, when, distance, external_id, user=1):
        return self.history.upsert_activity(user, source, "Run", when, external_id=external_id,
                                            distance_m=distance, elapsed_s=1800)

    def test_studio_153_monthly_coverage_counts_matches_and_boundaries(self):
        self.add("zepp", "2025-05-31T23:59:00Z", 5000, "z-may")
        self.add("strava", "2025-06-01T00:01:00Z", 5050, "s-june")
        self.add("coros", "2025-06-10T12:00:00Z", 8000, "c-match")
        self.add("strava", "2025-06-10T12:02:00Z", 8050, "s-match")
        self.add("strava", "2025-06-20T12:00:00Z", 6000, "s-only")
        self.add("zepp", "2025-07-02T12:00:00Z", 7000, "z-only")

        result = self.history.coverage(1, "2025-06")
        months = {row["month"]: row for row in result["months"]}
        self.assertEqual({"month": "2025-06", "strava": 3, "owned": 2, "matched": 2,
                          "strava_only": 1, "owned_only": 0}, months["2025-06"])
        self.assertNotIn("2025-05", months)
        self.assertEqual(["s-only"], [
            self.db.connect().execute("SELECT external_id FROM tr_source_activities WHERE id=?", (row["id"],)).fetchone()[0]
            for row in result["unmatched"]
        ])

    def test_studio_153_coverage_indexes_log_without_changing_strava_rows_or_other_athletes(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts "
                     "(source, external_id, user_id, activity_type, started_at, distance_meters, elapsed_time_seconds, title) "
                     "VALUES ('strava', 's1', 1, 'Run', '2025-08-01T10:00:00Z', 5000, 1800, 'Original'), "
                     "('strava', 'other', 2, 'Run', '2025-08-02T10:00:00Z', 6000, 2000, 'Other athlete')")
        self.db._commit()
        before = dict(conn.execute("SELECT * FROM trainer_imported_workouts WHERE external_id='s1'").fetchone())

        result = self.history.coverage(1, "2025-08")

        after = dict(conn.execute("SELECT * FROM trainer_imported_workouts WHERE external_id='s1'").fetchone())
        self.assertEqual(before, after)
        self.assertEqual(1, result["months"][0]["strava"])
        self.assertEqual(["s1"], [row["external_id"] for row in self.history.activities(1)])


if __name__ == "__main__":
    unittest.main()
