"""Studio #320 maintenance ownership and atomic claim contract."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.kitchen import connector, pages, thanksgiving_archive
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

    def _session_client(self, user_id):
        import api

        token = f"session-{user_id}"
        self.db.create_session(
            user_id, api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client = TestClient(api.app, follow_redirects=False)
        client.cookies.set(api.SESSION_COOKIE_NAME, token)
        return client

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

    def test_labels_escape_names_and_claim_requires_explicit_confirmation(self):
        self.db.connect().execute("UPDATE users SET display_name=? WHERE id=?", ("<script>alert(1)</script>", self.owner))
        self.db._commit()
        state = self.store.maintenance("meal", self.recipe, self.owner)
        meal = {"id": self.recipe, "display_title": "Synthetic soup", "display_instructions_text": "",
                "is_owner": True, "maintenance": state}
        detail = pages.recipe_page(meal=meal, sections=[], maintenance=state).body.decode()
        library = pages.library_page(meals=[meal]).body.decode()
        self.assertIn("Maintained by &lt;script&gt;alert(1)&lt;/script&gt;", detail)
        self.assertIn("Maintained by &lt;script&gt;alert(1)&lt;/script&gt;", library)
        self.assertIn("Source: Unknown", library)
        self.assertNotIn("<script>alert(1)</script>", detail + library)

        self._make_unclaimed()
        client = self._session_client(self.cook)
        import api
        with patch.object(api, "db", self.db):
            unconfirmed = client.post(f"/apps/recipes/meals/{self.recipe}/maintenance/claim")
            self.assertIn("maintenance_error=Confirm", unconfirmed.headers["location"])
            self.assertEqual("unclaimed", self.store.maintenance("meal", self.recipe, self.cook)["status"])
            claimed = client.post(
                f"/apps/recipes/meals/{self.recipe}/maintenance/claim", data={"confirmed": "true"}
            )
            self.assertIn("maintenance_done=You", claimed.headers["location"])
        self.assertEqual("Claiming Cook", self.store.maintenance("meal", self.recipe, self.cook)["maintainer_name"])

    def test_connector_reads_status_and_claims_only_when_confirmed(self):
        self._make_unclaimed()
        old_db = connector.shopping._state.get("db")
        connector.shopping._state["db"] = self.db
        reset_current_user_id(self.token)
        self.token = set_current_user_id(self.cook)
        try:
            recipe = connector.get_recipe({"recipe_id": self.recipe})
            self.assertEqual("unclaimed", recipe["maintenance"]["status"])
            with self.assertRaisesRegex(Exception, "explicitly asked"):
                connector.claim_recipe_maintenance({"recipe_id": self.recipe, "confirmed": False})
            result = connector.claim_recipe_maintenance({"recipe_id": self.recipe, "confirmed": True})
            self.assertEqual("maintained", result["maintenance"]["status"])
        finally:
            connector.shopping._state["db"] = old_db

    def test_archive_reconciliation_is_private_exact_reviewed_and_idempotent(self):
        dish = {"id": 41, "name": "Synthetic soup", "category": "main", "cook": "Cook",
                "ingredients_text": "water", "instructions_text": "simmer", "notes": "private",
                "size_label": "As written", "steps": []}
        old_state = dict(thanksgiving_archive._state)
        thanksgiving_archive.configure(self.db)
        thanksgiving_archive.save(self.owner, {"title": "Dinner", "dinner_at": "2026-11-26T17:00:00"}, [dish])
        try:
            dry = thanksgiving_archive.reconcile_recipes(self.owner)
            self.assertTrue(dry["dry_run"])
            self.assertEqual("matched", dry["results"][0]["status"])
            self.assertNotIn("notes", dry["results"][0])
            applied = thanksgiving_archive.reconcile_recipes(self.owner, {41: self.recipe})
            self.assertEqual("linked", applied["results"][0]["status"])
            again = thanksgiving_archive.reconcile_recipes(self.owner)
            self.assertEqual("already_linked", again["results"][0]["status"])
            self.assertEqual(1, self.db.connect().execute(
                "SELECT COUNT(*) FROM kitchen_tg_recipe_links WHERE user_id=?", (self.owner,)
            ).fetchone()[0])
        finally:
            thanksgiving_archive._state.update(old_state)

    def test_archive_reconciliation_rejects_foreign_and_stale_matches(self):
        dish = {"id": 42, "name": "Synthetic soup", "category": "main", "ingredients_text": "water",
                "instructions_text": "simmer", "size_label": "As written", "steps": []}
        old_state = dict(thanksgiving_archive._state)
        thanksgiving_archive.configure(self.db)
        thanksgiving_archive.save(self.owner, {"title": "Dinner", "dinner_at": "2026-11-26T17:00:00"}, [dish])
        try:
            with self.assertRaisesRegex(ValueError, "reviewed personal recipe match"):
                thanksgiving_archive.reconcile_recipes(self.owner, {42: 999999})
            self.db.connect().execute("UPDATE recipe_complete_meals SET user_id=? WHERE id=?", (self.other, self.recipe))
            self.db._commit()
            result = thanksgiving_archive.reconcile_recipes(self.owner)
            self.assertEqual("source_only", result["results"][0]["status"])
            self.assertIsNone(result["results"][0]["recipe_id"])
        finally:
            thanksgiving_archive._state.update(old_state)


if __name__ == "__main__": unittest.main()
