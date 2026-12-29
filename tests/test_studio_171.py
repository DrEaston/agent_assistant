"""Studio #171: Trainer data boundaries are decided per workout source."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import connector, routes, source_policy, strava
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

    def add(self, source, external_id, title, day="2026-12-10", user=None):
        return self.db.add_trainer_imported_workout(
            source=source, external_id=external_id, activity_type="Run", workout_category="run",
            title=title, started_at=f"{day}T07:00:00Z", distance_meters=5000,
            moving_time_seconds=1500, user_id=user or self.user)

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

    def test_studio_171_owner_pages_keep_full_strava_stats_while_ai_filters_rows(self):
        self.add("strava", "owner-strava", "Owner-visible Strava run")
        self.add("coros", "owner-coros", "AI-eligible COROS run")

        owner_summary = strava.summary(self.db, self.user, weeks=52)
        self.assertEqual(owner_summary["total"], 2)
        self.assertEqual(sum(week["run_miles"] for week in owner_summary["weeks"]), 6.2)
        self.assertEqual(connector.log_totals({"weeks": 52})["total"], 1)
        self.assertEqual(
            [run["title"] for run in connector.run({"date": "2026-12-10"})["runs"]],
            ["AI-eligible COROS run"],
        )

    def test_studio_171_owner_reflection_survives_on_a_strava_run_without_exposing_it(self):
        workout_id = self.add("strava", "reflection-strava", "Provider-owned title")

        result = connector.save_run_reflection({
            "date": "2026-12-10", "source": "strava", "note": "My own reflection", "feel": 7,
        })

        self.assertEqual(
            result,
            {"saved": True, "date": "2026-12-10", "dismissed_checkin": False, "suppressed_prompts": True,
             "message": "Saved his reflection without sharing activity fields from its provider."},
        )
        reflection = self.db.get_trainer_run_reflections(workout_id)[0]
        self.assertEqual(reflection["notes"], "My own reflection")
        self.assertEqual(reflection["rpe"], 7)

    def test_studio_171_invited_athlete_rows_are_filtered_per_source_and_user(self):
        athlete = self.db.create_user("athlete@example.test", "Athlete", "x", role="runner")
        self.add("strava", "athlete-strava", "Athlete Strava", user=athlete)
        self.add("coros", "athlete-coros", "Athlete COROS", user=athlete)
        self.add("coros", "owner-coros", "Owner COROS")

        self.assertEqual(strava.summary(self.db, athlete, weeks=52)["total"], 2)
        ai_summary = strava.summary(self.db, athlete, weeks=52, allowed_use="ai")
        self.assertEqual(ai_summary["total"], 1)
        self.assertEqual(ai_summary["recent"][0]["title"], "Athlete COROS")
        self.assertEqual(connector.log_totals({"weeks": 52})["total"], 1)


if __name__ == "__main__":
    unittest.main()
