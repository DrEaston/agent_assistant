"""Studio #339 exact cookbook-maintenance reconciliation."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen import connector
from apps.kitchen.cookbooks import CookbookStore, MaintenanceConflict, MaintenanceError
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class Studio339CookbookCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "cookbook.db")); self.db.init()
        self.user = self.db.create_user("cook@example.com", "Cook", "x")
        self.other = self.db.create_user("other@example.com", "Other", "x")
        self.token = set_current_user_id(self.user)
        self.keep = self.db.create_saved_recipe_meal("Keep", "water", "cook", "private")
        self.release = self.db.create_saved_recipe_meal("Release", "water", "cook", "private")
        self.store = CookbookStore(self.db)
        self.store.sync()

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()

    def test_preview_changes_nothing_and_apply_releases_only_maintenance(self):
        before_recipe = dict(self.db.connect().execute(
            "SELECT * FROM recipe_complete_meals WHERE id=?", (self.release,)
        ).fetchone())
        before_owner = dict(self.store.owner("meal", self.release))

        preview = self.store.reconcile_my_maintenance([self.keep], apply=False, user_id=self.user)
        self.assertTrue(preview["dry_run"])
        self.assertEqual([self.keep], [item["id"] for item in preview["kept"]])
        self.assertEqual([self.release], [item["id"] for item in preview["released"]])
        self.assertEqual("maintained", self.store.maintenance("meal", self.release, self.user)["status"])

        applied = self.store.reconcile_my_maintenance([self.keep], apply=True, user_id=self.user)
        self.assertFalse(applied["dry_run"])
        self.assertEqual("unclaimed", self.store.maintenance("meal", self.release, self.user)["status"])
        self.assertTrue(self.store.maintenance("meal", self.release, self.user)["can_claim"])
        self.assertEqual(before_recipe, dict(self.db.connect().execute(
            "SELECT * FROM recipe_complete_meals WHERE id=?", (self.release,)
        ).fetchone()))
        self.assertEqual(before_owner, self.store.owner("meal", self.release))
        self.assertEqual("released", self.db.connect().execute(
            "SELECT action FROM recipe_maintenance_audit WHERE recipe_id=?", (self.release,)
        ).fetchone()[0])

    def test_kept_unclaimed_recipe_is_claimed_but_other_maintainer_blocks_all(self):
        self.db.connect().execute(
            "UPDATE recipe_maintenance SET maintainer_user_id=NULL, claim_eligible=1 WHERE recipe_id=?",
            (self.keep,),
        )
        self.db._commit()
        self.store.reconcile_my_maintenance([self.keep], apply=True, user_id=self.user)
        self.assertEqual("Cook", self.store.maintenance("meal", self.keep, self.user)["maintainer_name"])

        self.db.connect().execute(
            "UPDATE recipe_maintenance SET maintainer_user_id=?, claim_eligible=0 WHERE recipe_id=?",
            (self.user, self.release),
        )
        self.db.connect().execute(
            "UPDATE recipe_maintenance SET maintainer_user_id=?, claim_eligible=0 WHERE recipe_id=?",
            (self.other, self.keep),
        )
        self.db._commit()
        with self.assertRaises(MaintenanceConflict):
            self.store.reconcile_my_maintenance([self.keep], apply=True, user_id=self.user)
        self.assertEqual("maintained", self.store.maintenance("meal", self.release, self.user)["status"])

    def test_requires_identity_access_nonempty_set_and_explicit_connector_confirmation(self):
        with self.assertRaises(MaintenanceError):
            self.store.reconcile_my_maintenance([], user_id=self.user)
        with self.assertRaises(MaintenanceError):
            self.store.reconcile_my_maintenance([999999], user_id=self.user)

        old_db = connector.shopping._state.get("db")
        connector.shopping._state["db"] = self.db
        try:
            with self.assertRaisesRegex(ToolError, "explicit confirmation"):
                connector.reconcile_my_recipe_maintenance(
                    {"keep_recipe_ids": [self.keep], "apply": True, "confirmed": False}
                )
            result = connector.reconcile_my_recipe_maintenance(
                {"keep_recipe_ids": [self.keep], "apply": False, "confirmed": False}
            )
            self.assertTrue(result["dry_run"])
        finally:
            connector.shopping._state["db"] = old_db

    def test_maintainer_can_correct_own_display_name_only_with_confirmation(self):
        old_db = connector.shopping._state.get("db")
        connector.shopping._state["db"] = self.db
        try:
            with self.assertRaisesRegex(ToolError, "explicit confirmation"):
                connector.correct_my_recipe_maintainer_name(
                    {"recipe_id": self.keep, "display_name": "Correct Cook", "confirmed": False}
                )
            result = connector.correct_my_recipe_maintainer_name(
                {"recipe_id": self.keep, "display_name": "Correct Cook", "confirmed": True}
            )
            self.assertEqual("Correct Cook", result["maintainer_name"])
            self.assertEqual(
                "Correct Cook", self.store.maintenance("meal", self.keep, self.user)["maintainer_name"]
            )
            self.db.connect().execute(
                "UPDATE recipe_maintenance SET maintainer_user_id=? WHERE recipe_id=?",
                (self.other, self.release),
            )
            self.db._commit()
            with self.assertRaisesRegex(ToolError, "current maintainer"):
                connector.correct_my_recipe_maintainer_name(
                    {"recipe_id": self.release, "display_name": "Wrong", "confirmed": True}
                )
        finally:
            connector.shopping._state["db"] = old_db


if __name__ == "__main__":
    unittest.main()
