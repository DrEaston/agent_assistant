"""Studio #142: synthetic accounts prove cross-app ownership and explicit sharing fail closed."""

import tempfile
import unittest
from pathlib import Path

from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio142MultiUserReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "multi-user.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.pilot = self.db.create_user("pilot@example.com", "Pilot", "x")
        self.coach = self.db.create_user("coach@example.com", "Coach", "x")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_142_sessions_resolve_only_the_exact_active_account(self):
        self.db.create_session(self.owner, "owner-token", "2099-01-01T00:00:00")
        self.db.create_session(self.pilot, "pilot-token", "2099-01-01T00:00:00")
        self.assertEqual(self.owner, self.db.get_session_user("owner-token", "2026-01-01")["id"])
        self.assertEqual(self.pilot, self.db.get_session_user("pilot-token", "2026-01-01")["id"])
        self.assertIsNone(self.db.get_session_user("made-up", "2026-01-01"))
        self.db.connect().execute("UPDATE users SET status = 'disabled' WHERE id = ?", (self.pilot,))
        self.db._commit()
        self.assertIsNone(self.db.get_session_user("pilot-token", "2026-01-01"))

    def test_studio_142_project_sharing_and_revocation_are_owner_scoped(self):
        with AsUser(self.owner):
            project_id = self.db.add_project("Synthetic private project")
            self.assertTrue(self.db.share_project(project_id, self.pilot, "view"))
        with AsUser(self.pilot):
            self.assertEqual(project_id, self.db.get_project_by_id(project_id)["id"])
            self.assertFalse(self.db.share_project(project_id, self.coach, "edit"))
            self.assertFalse(self.db.unshare_project(project_id, self.pilot))
        with AsUser(self.coach):
            self.assertIsNone(self.db.get_project_by_id(project_id))
        with AsUser(self.owner):
            self.assertTrue(self.db.unshare_project(project_id, self.pilot))
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_project_by_id(project_id))

    def test_studio_142_recipe_ids_require_owner_or_explicit_edit_share(self):
        with AsUser(self.owner):
            meal_id = self.db.create_saved_recipe_meal("Private pilot meal", "one", "two", visibility="private")
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_recipe_complete_meal(meal_id))
            self.assertFalse(self.db.update_recipe_complete_meal_edits(meal_id, title="stolen"))
            self.assertFalse(self.db.share_recipe("meal", meal_id, self.coach, "edit"))
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", meal_id, self.pilot, "view"))
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_recipe_complete_meal(meal_id))  # private stays owner-only
            self.assertFalse(self.db.update_recipe_complete_meal_edits(meal_id, title="still blocked"))
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", meal_id, self.pilot, "edit"))
        with AsUser(self.pilot):
            self.assertTrue(self.db.update_recipe_complete_meal_edits(meal_id, title="approved edit"))
        with AsUser(self.owner):
            self.assertEqual("approved edit", self.db.get_recipe_complete_meal(meal_id)["edited_title"])
            self.assertTrue(self.db.unshare_recipe("meal", meal_id, self.pilot))
        with AsUser(self.pilot):
            self.assertFalse(self.db.update_recipe_complete_meal_edits(meal_id, title="revoked edit"))

    def test_studio_142_trainer_activity_and_session_ids_follow_grants(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_profiles (user_id, mode) VALUES (?, 'coach')", (self.coach,))
        conn.execute(
            "INSERT INTO trainer_workouts (slug, title, workout_type) VALUES ('synthetic', 'Synthetic', 'run')"
        )
        workout_id = conn.execute("SELECT id FROM trainer_workouts WHERE slug = 'synthetic'").fetchone()["id"]
        self.db._commit()
        with AsUser(self.owner):
            activity_id = self.db.add_trainer_imported_workout("owner-run", title="Owner run")
            session_id = self.db.add_trainer_session(workout_id)
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_trainer_imported_workout(activity_id))
            self.assertIsNone(self.db.get_trainer_session(session_id))
            self.assertFalse(self.db.complete_trainer_session(session_id, "tampered"))
            self.assertFalse(self.db.delete_trainer_session(session_id))
        conn.execute(
            "INSERT INTO trainer_coach_grants (athlete_user_id, coach_user_id) VALUES (?, ?)",
            (self.owner, self.coach),
        )
        self.db._commit()
        with AsUser(self.coach):
            self.assertEqual(activity_id, self.db.get_trainer_imported_workout(activity_id)["id"])
            assigned = self.db.add_trainer_session(workout_id, user_id=self.owner,
                                                   assigned_by_coach_user_id=self.coach)
            self.assertIsNotNone(assigned)
        conn.execute(
            "UPDATE trainer_coach_grants SET status = 'revoked', revoked_at = CURRENT_TIMESTAMP "
            "WHERE athlete_user_id = ? AND coach_user_id = ?",
            (self.owner, self.coach),
        )
        self.db._commit()
        with AsUser(self.coach):
            self.assertIsNone(self.db.get_trainer_imported_workout(activity_id))
            self.assertIsNone(self.db.add_trainer_session(workout_id, user_id=self.owner))
        with AsUser(self.owner):
            self.assertTrue(self.db.complete_trainer_session(session_id, "mine"))
            self.assertTrue(self.db.reopen_trainer_session(session_id))
            self.assertTrue(self.db.delete_trainer_session(session_id))


if __name__ == "__main__":
    unittest.main()
