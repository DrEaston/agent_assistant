import os
import tempfile
import unittest

from database import Database
from apps.trainer.activity_history import ActivityHistory, activity_fingerprint


class Studio153OwnedHistoryTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = Database(self.path)
        self.history = ActivityHistory(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        os.unlink(self.path)

    def add(self, user, source, when, distance, external_id=None, elapsed=1800):
        return self.history.upsert_activity(
            user, source, "Run", when, external_id=external_id,
            distance_m=distance, elapsed_s=elapsed, provenance={"provider": source},
        )

    def test_studio_153_source_identity_is_idempotent_and_keeps_provenance(self):
        first = self.add(1, "zepp", "2025-01-02T12:00:00+00:00", 5000)
        second = self.add(1, "zepp", "2025-01-02T12:00:00Z", 5000)
        other_source = self.add(1, "strava", "2025-01-02T12:00:00Z", 5000)
        other_athlete = self.add(2, "zepp", "2025-01-02T12:00:00Z", 5000)
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["id"], other_source["id"])
        self.assertNotEqual(first["id"], other_athlete["id"])
        self.assertEqual(2, len(self.history.activities(1)))
        self.assertEqual('{"provider":"zepp"}', second["provenance_json"])
        self.assertEqual(activity_fingerprint("Run", "2025-01-02T07:00:00-05:00", 5000, 1800), second["fingerprint"])

    def test_matching_is_deterministic_and_isolated_by_athlete(self):
        owned = self.add(1, "zepp", "2025-02-01T10:00:00Z", 10000, "z1", 3600)
        strava = self.add(1, "strava", "2025-02-01T10:02:00Z", 10080, "s1", 3610)
        self.add(2, "strava", "2025-02-01T10:00:00Z", 10000, "other", 3600)
        self.assertEqual(1, len(self.history.recompute_matches(1)))
        second = self.history.recompute_matches(1)
        self.assertEqual(1, len(second))
        self.assertEqual({owned["id"], strava["id"]}, {second[0]["left_activity_id"], second[0]["right_activity_id"]})
        self.assertEqual([], list(self.history.recompute_matches(2)))

    def test_ambiguous_or_out_of_tolerance_runs_stay_unmatched(self):
        owned = self.add(1, "zepp", "2025-03-01T10:00:00Z", 5000, "z1")
        strava = self.add(1, "strava", "2025-03-01T09:59:00Z", 5000, "s1")
        self.add(1, "strava", "2025-03-01T10:01:00Z", 5000, "s2")
        self.add(1, "coros", "2025-04-01T10:00:00Z", 5000, "c1")
        self.add(1, "strava", "2025-04-01T10:06:00Z", 5000, "s3")
        self.assertEqual([], list(self.history.recompute_matches(1)))
        self.history.set_manual_match(1, owned["id"], strava["id"])
        matches = self.history.recompute_matches(1)
        self.assertEqual(1, len(matches))
        self.assertEqual(1, matches[0]["human_override"])
        with self.assertRaises(ValueError):
            self.history.set_manual_match(2, owned["id"], strava["id"])


if __name__ == "__main__":
    unittest.main()
