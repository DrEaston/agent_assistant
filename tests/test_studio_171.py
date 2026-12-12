"""Studio #171: Trainer data boundaries are decided per workout source."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import connector, routes, source_policy
from database import Database, reset_current_user_id, set_current_user_id


class Studio171PerWorkoutPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-171.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.saved_state = dict(routes._state)
        routes._state.clear()
        routes._state["db"] = self.db
        self.token = set_current_user_id(self.user)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved_state)
        self.tmp.cleanup()

    def add(self, source, external_id, title, day="2026-12-10"):
        self.db.add_trainer_imported_workout(
            source=source, external_id=external_id, activity_type="Run", workout_category="run",
            title=title, started_at=f"{day}T07:00:00Z", distance_meters=5000,
            moving_time_seconds=1500, user_id=self.user)

    def test_studio_171_account_with_strava_keeps_allowed_ai_rows_working(self):
        self.add("strava", "blocked", "Strava must stay private")
        self.add("coros", "allowed", "COROS can reach AI")
        self.assertTrue(connector.ai_allowed(self.user))
        self.assertEqual(connector.log_totals({"weeks": 52})["total"], 1)
        mixed = connector.run({"date": "2026-12-10"})
        self.assertEqual([run["title"] for run in mixed["runs"]], ["COROS can reach AI"])
        self.assertIsNone(connector._run(self.user, "blocked", []))
        week = connector.this_week({"week": "2026-12-07"})
        activities = [activity for day in week["days"] for activity in day["strava"]]
        self.assertEqual([activity["title"] for activity in activities], ["COROS can reach AI"])
        self.assertNotIn("source", activities[0])

    def test_studio_171_strava_only_is_quietly_empty_not_account_refusal(self):
        self.add("strava", "blocked", "Strava must stay private")
        self.assertTrue(connector.ai_allowed(self.user))
        self.assertEqual(connector.log_totals({"weeks": 52})["total"], 0)
        self.assertEqual(connector.run({"date": "2026-12-10"})["runs"], [])

    def test_studio_171_owned_files_are_allowed_and_unknown_sources_fail_closed(self):
        for source in ("dieter", "zepp", "fit"):
            self.assertTrue(source_policy.allows(source, "ai"))
            self.assertTrue(source_policy.allows(source, "research"))
            self.assertFalse(source_policy.allows(source, "coach"))
        for use in source_policy.USES:
            self.assertFalse(source_policy.allows("future-provider", use))
        for source in ("strava", "coros"):
            self.assertFalse(source_policy.allows(source, "coach"))
        self.assertFalse(source_policy.allows("strava", "ai"))
        self.assertFalse(source_policy.allows("strava", "research"))


if __name__ == "__main__":
    unittest.main()
