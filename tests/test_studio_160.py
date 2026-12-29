"""Studio #160: personal reflections are not provider activity data."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import connector, routes
from database import Database, reset_current_user_id, set_current_user_id


class Studio160ReflectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-160.db"))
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

    def add_run(self, source, day, external_id):
        self.db.add_trainer_imported_workout(
            source=source, external_id=external_id, activity_type="Run", workout_category="run",
            title="Provider title must not leave this boundary", started_at=f"{day}T07:00:00Z",
            distance_meters=5000, user_id=self.user)

    def reflection(self, source):
        return self.db.connect().execute(
            "SELECT r.* FROM trainer_run_reflections r JOIN trainer_imported_workouts w "
            "ON w.id=r.imported_workout_id WHERE r.user_id=? AND w.source=?", (self.user, source)).fetchone()

    def test_studio_160_mixed_source_day_saves_only_the_chosen_personal_reflection(self):
        self.add_run("strava", "2026-12-10", "strava-copy")
        self.add_run("coros", "2026-12-10", "coros-owned")
        self.assertTrue(connector.ai_allowed(self.user))  # #171 gates rows rather than the whole account
        result = connector.save_run_reflection(
            {"date": "2026-12-10", "source": "coros", "feel": 6, "note": "Felt smooth."})
        self.assertEqual(result, {
            "saved": True, "date": "2026-12-10", "dismissed_checkin": False, "suppressed_prompts": True,
            "message": "Saved his reflection without sharing activity fields from its provider.",
        })
        self.assertEqual(self.reflection("coros")["notes"], "Felt smooth.")
        self.assertIsNone(self.reflection("strava"))

    def test_studio_160_coros_only_reflection_and_ai_policy_still_work(self):
        self.add_run("coros", "2026-12-09", "coros-only")
        self.assertTrue(connector.ai_allowed(self.user))
        connector.save_run_reflection({"date": "2026-12-09", "note": "Strong finish."})
        self.assertEqual(self.reflection("coros")["notes"], "Strong finish.")

    def test_studio_160_strava_only_accepts_words_without_returning_activity_fields(self):
        self.add_run("strava", "2026-12-08", "strava-only")
        self.assertTrue(connector.ai_allowed(self.user))
        result = connector.save_run_reflection({"date": "2026-12-08", "feel": 4, "note": "Heavy legs."})
        self.assertEqual(set(result), {"saved", "date", "message", "dismissed_checkin", "suppressed_prompts"})
        self.assertEqual((self.reflection("strava")["rpe"], self.reflection("strava")["notes"]),
                         (4, "Heavy legs."))

    def test_studio_160_existing_reflection_is_edited_and_recovery_words_remain_available(self):
        self.add_run("strava", "2026-12-07", "existing")
        connector.save_run_reflection({"date": "2026-12-07", "note": "First note."})
        original_id = self.reflection("strava")["id"]
        connector.save_run_reflection({"date": "2026-12-07", "note": "Edited note."})
        self.assertEqual((self.reflection("strava")["id"], self.reflection("strava")["notes"]),
                         (original_id, "Edited note."))
        connector.save_recovery({"answer": "My own check-in", "read": "fresh"})
        self.assertEqual(connector.recent_recovery({"limit": 1})["check_ins"][0]["answer"],
                         "My own check-in")


if __name__ == "__main__":
    unittest.main()
