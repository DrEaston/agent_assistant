"""Studio #320 maintenance ownership and atomic claim contract."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore, MaintenanceConflict, MaintenanceError
from database import Database, reset_current_user_id, set_current_user_id


class Studio320RecipeMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "maintenance.db")); self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner Cook", "x")
        self.cook = self.db.create_user("cook@example.com", "Claiming Cook", "x")
        self.other = self.db.create_user("other@example.com", "Other Cook", "x")
        self.token = set_current_user_id(self.owner)
        self.recipe = self.db.create_saved_recipe_meal("Synthetic soup", "water", "simmer", "private")
        self.store = CookbookStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()

    def _make_unclaimed(self):
        self.store.sync()
        self.db.connect().execute(
            """UPDATE recipe_maintenance SET maintainer_user_id=NULL, claim_eligible=1,
                      established_by='stock_import' WHERE recipe_kind='meal' AND recipe_id=?""",
            (self.recipe,),
        )
        self.db.connect().execute(
            """INSERT INTO recipe_shares(recipe_kind,recipe_id,owner_user_id,shared_with_user_id)
               VALUES('meal',?,?,?)""", (self.recipe, self.owner, self.cook),
        )
        self.db._commit()

    def test_schema_is_first_use_and_owned_recipe_backfill_is_stable(self):
        self.assertIsNone(self.db.connect().execute(
            "SELECT name FROM sqlite_master WHERE name='recipe_maintenance'"
        ).fetchone())
        state = self.store.maintenance("meal", self.recipe, self.owner)
        self.assertEqual("maintained", state["status"])
        self.assertEqual("Owner Cook", state["maintainer_name"])
        self.assertFalse(state["can_claim"])
        self.store.sync()
        self.assertEqual(1, self.db.connect().execute(
            "SELECT COUNT(*) FROM recipe_maintenance WHERE recipe_kind='meal' AND recipe_id=?",
            (self.recipe,),
        ).fetchone()[0])

    def test_projection_requires_identity_and_access_and_exposes_no_ids(self):
        reset_current_user_id(self.token)
        self.assertIsNone(self.store.maintenance("meal", self.recipe))
        self.token = set_current_user_id(self.owner)
        self.assertIsNone(self.store.maintenance("meal", self.recipe, self.other))
        state = self.store.maintenance("meal", self.recipe, self.owner)
        self.assertEqual(
            {"can_claim", "claim_eligible", "maintainer_name", "recommendation", "status"},
            set(state),
        )

    def test_explicit_claim_preserves_owner_provenance_and_visibility(self):
        self._make_unclaimed()
        before = dict(self.db.connect().execute(
            "SELECT * FROM recipe_complete_meals WHERE id=?", (self.recipe,)
        ).fetchone())
        owner_before = dict(self.store.owner("meal", self.recipe))
        claimed = self.store.claim_maintenance("meal", self.recipe, self.cook)
        after = dict(self.db.connect().execute(
            "SELECT * FROM recipe_complete_meals WHERE id=?", (self.recipe,)
        ).fetchone())
        self.assertEqual("maintained", claimed["status"])
        self.assertEqual("Claiming Cook", claimed["maintainer_name"])
        self.assertEqual(before, after)
        self.assertEqual(owner_before, self.store.owner("meal", self.recipe))
        self.assertEqual("claimed", self.db.connect().execute(
            "SELECT action FROM recipe_maintenance_audit"
        ).fetchone()[0])

    def test_claim_is_idempotent_for_winner_and_conflicts_for_everyone_else(self):
        self._make_unclaimed()
        first = self.store.claim_maintenance("meal", self.recipe, self.cook)
        second = CookbookStore(self.db).claim_maintenance("meal", self.recipe, self.cook)
        self.assertEqual(first, second)
        with self.assertRaises(MaintenanceConflict):
            self.store.claim_maintenance("meal", self.recipe, self.owner)
        self.assertEqual(1, self.db.connect().execute(
            "SELECT COUNT(*) FROM recipe_maintenance_audit"
        ).fetchone()[0])

    def test_guessed_shared_and_nonclaimable_boundaries(self):
        with self.assertRaises(MaintenanceError):
            self.store.claim_maintenance("meal", 999999, self.owner)
        with self.assertRaises(MaintenanceError):
            self.store.claim_maintenance("meal", self.recipe, self.other)
        self.assertEqual(
            "maintained", self.store.claim_maintenance("meal", self.recipe, self.owner)["status"]
        )
        self._make_unclaimed()
        self.assertEqual("claim", self.store.maintenance("meal", self.recipe, self.cook)["recommendation"])


if __name__ == "__main__": unittest.main()
