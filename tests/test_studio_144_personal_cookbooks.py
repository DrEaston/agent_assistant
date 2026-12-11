"""Studio #144 owned cookbook foundation."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen import connector as kitchen_connector, recipe_changes
from apps.kitchen.shopping import router as shopping
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio144PersonalCookbooksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "cookbooks.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.pilot = self.db.create_user("pilot@example.com", "Pilot", "x")
        self.store = CookbookStore(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_144_owned_cookbooks_require_owner_or_explicit_share(self):
        with AsUser(self.owner):
            meal_id = self.db.create_saved_recipe_meal("Synthetic soup", "water", "warm")
            self.store.sync()
            self.assertTrue(self.store.is_owner("meal", meal_id))
            self.assertEqual("Owner", self.store.owner("meal", meal_id)["display_name"])
        with AsUser(self.pilot):
            self.assertFalse(self.store.can_view("meal", meal_id))
            self.assertEqual([], list(self.db.get_recipe_complete_meals()))
            self.assertIsNone(self.db.get_recipe_complete_meal(meal_id))
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", meal_id, self.pilot, "view"))
        with AsUser(self.pilot):
            self.assertTrue(self.store.can_view("meal", meal_id))
            self.assertTrue(self.store.can_copy("meal", meal_id))
            self.assertEqual(meal_id, self.db.get_recipe_complete_meal(meal_id)["id"])

    def test_studio_144_legacy_recipes_get_deterministic_owner_metadata(self):
        conn = self.db.connect()
        conn.execute(
            """INSERT INTO recipe_complete_meals
               (source_group_id, title, status, user_id) VALUES (-99, 'Legacy synthetic', 'ready', NULL)"""
        )
        meal_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.db._commit()
        self.store.sync()
        self.assertEqual(self.owner, self.store.owner("meal", meal_id)["owner_user_id"])
        self.assertEqual(self.owner, conn.execute(
            "SELECT user_id FROM recipe_complete_meals WHERE id = ?", (meal_id,)
        ).fetchone()[0])

    def test_studio_144_owner_controls_view_only_share_and_immediate_revocation(self):
        stranger = self.db.create_user("stranger@example.com", "Stranger", "x")
        with AsUser(self.owner):
            meal_id = self.db.create_saved_recipe_meal("Private synthetic pie", "flour", "bake", "private")
            self.assertFalse(self.db.share_recipe("meal", meal_id, self.owner, "view"))
            self.assertFalse(self.db.share_recipe("meal", meal_id, 999999, "view"))
            self.assertFalse(self.db.share_recipe("meal", meal_id, self.pilot, "edit"))
            self.assertTrue(self.db.share_recipe("meal", meal_id, self.pilot, "view"))
            self.assertEqual("Pilot", self.db.get_recipe_shares("meal", meal_id)[0]["display_name"])
        with AsUser(self.pilot):
            self.assertEqual(meal_id, self.db.get_recipe_complete_meal(meal_id)["id"])
            self.assertFalse(self.db.update_recipe_complete_meal_edits(meal_id, title="not mine"))
            self.assertFalse(self.db.unshare_recipe("meal", meal_id, self.pilot))
        with AsUser(stranger):
            self.assertIsNone(self.db.get_recipe_complete_meal(meal_id))
            self.assertEqual([], list(self.db.get_recipe_complete_meals()))
        with AsUser(self.owner):
            self.assertTrue(self.db.unshare_recipe("meal", meal_id, self.pilot))
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_recipe_complete_meal(meal_id))
            self.assertEqual([], list(self.db.get_recipe_complete_meals()))

    def test_studio_144_variation_is_independent_with_attribution_and_history(self):
        with AsUser(self.owner):
            source_id = self.db.create_saved_recipe_meal(
                "Synthetic stew", "beans", "simmer", "private"
            )
            self.assertTrue(self.db.share_recipe("meal", source_id, self.pilot, "view"))
        with AsUser(self.pilot):
            copy_id = self.store.copy_meal(source_id)
            self.assertNotEqual(source_id, copy_id)
            lineage = self.store.lineage("meal", copy_id)
            self.assertEqual(source_id, lineage["parent_id"])
            self.assertEqual(source_id, lineage["original_id"])
            self.assertEqual("Owner", lineage["parent_owner_name"])
            self.assertTrue(lineage["parent_visible"])
            creation = recipe_changes.history(self.db, copy_id)[0]
            self.assertEqual("Saved as an independent variation", creation["summary"])
            self.assertFalse(creation["restorable"])
            self.assertTrue(self.db.update_recipe_complete_meal_edits(copy_id, title="Pilot stew"))
            self.db.add_recipe_change_log(
                "meal", copy_id, "make mine", "Changed variation", ["title"],
                {"title": "Synthetic stew"}, {"title": "Pilot stew"}, "test",
            )
            self.assertEqual(2, len(self.db.get_recipe_change_log("meal", copy_id)))
            self.assertEqual([], list(self.db.get_recipe_change_log("meal", source_id)))
        with AsUser(self.owner):
            self.assertEqual("Synthetic stew", self.db.get_recipe_complete_meal(source_id)["title"])
            self.assertIsNone(self.db.get_recipe_complete_meal(copy_id))
            self.assertTrue(self.db.unshare_recipe("meal", source_id, self.pilot))
        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_recipe_complete_meal(source_id))
            self.assertEqual(copy_id, self.db.get_recipe_complete_meal(copy_id)["id"])
            self.assertFalse(self.store.lineage("meal", copy_id)["parent_visible"])

    def test_studio_144_cooking_notes_are_private_per_cook_and_keep_history(self):
        with AsUser(self.owner):
            meal_id = self.db.create_saved_recipe_meal(
                "Synthetic noodles", "noodles", "boil", "private"
            )
            self.assertTrue(self.db.share_recipe("meal", meal_id, self.pilot, "view"))
            self.assertTrue(self.store.save_cooking_note("meal", meal_id, "Use less salt"))
        with AsUser(self.pilot):
            self.assertEqual("", self.store.cooking_note("meal", meal_id))
            self.assertTrue(self.store.save_cooking_note("meal", meal_id, "Add lemon"))
            self.assertTrue(self.store.save_cooking_note("meal", meal_id, "Add lemon and herbs"))
            self.assertEqual("Add lemon and herbs", self.store.cooking_note("meal", meal_id))
            self.assertEqual(
                ["Add lemon and herbs", "Add lemon"],
                [row["note"] for row in self.store.cooking_note_history("meal", meal_id)],
            )
        with AsUser(self.owner):
            self.assertEqual("Use less salt", self.store.cooking_note("meal", meal_id))
            self.assertEqual(1, len(self.store.cooking_note_history("meal", meal_id)))
            self.assertTrue(self.db.unshare_recipe("meal", meal_id, self.pilot))
        with AsUser(self.pilot):
            self.assertEqual("", self.store.cooking_note("meal", meal_id))
            self.assertEqual([], self.store.cooking_note_history("meal", meal_id))
            self.assertFalse(self.store.save_cooking_note("meal", meal_id, "Cannot change after revocation"))

    def test_studio_144_synthetic_two_cook_permission_and_compatibility_gate(self):
        import api

        old_db = api.db
        old_shopping = dict(shopping._state)
        self.addCleanup(setattr, api, "db", old_db)
        self.addCleanup(shopping._state.update, old_shopping)
        api.db = self.db
        shopping.configure(
            self.db,
            meal_sources=api.shopping_meal_sources,
            pending_meals=api.shopping_pending_meals,
            component_sources=api.shopping_component_sources,
        )

        with AsUser(self.owner):
            source_id = self.db.create_saved_recipe_meal(
                "Synthetic roast", "2 carrots\n1 onion", "Roast until tender", "private"
            )
            private_id = self.db.create_saved_recipe_meal(
                "Owner-only synthetic salad", "lettuce", "Toss", "private"
            )
            self.assertTrue(self.store.save_cooking_note("meal", source_id, "Owner note"))
            self.assertEqual(
                {source_id, private_id},
                {row["id"] for row in self.db.get_recipe_complete_meals()},
            )
            shared = kitchen_connector.share_recipe(
                {"recipe_id": source_id, "recipient_email": "pilot@example.com"}
            )
            self.assertEqual({"recipe_id": source_id, "shared_with": "Pilot", "permission": "view"}, shared)

        with AsUser(self.pilot):
            self.assertEqual(
                [source_id], [row["id"] for row in self.db.get_recipe_complete_meals()]
            )
            self.assertIsNone(self.db.get_recipe_complete_meal(private_id))
            self.assertEqual("", kitchen_connector.get_recipe({"recipe_id": source_id})["my_cooking_note"])
            kitchen_connector.save_cooking_note({"recipe_id": source_id, "note": "Pilot note"})
            variation_id = self.store.copy_meal(source_id)
            self.assertTrue(
                self.db.update_recipe_complete_meal_edits(
                    variation_id, title="Pilot roast", ingredients_text="3 carrots"
                )
            )
            self.db.add_recipe_change_log(
                "meal", variation_id, "independent edit", "Changed pilot variation",
                ["title", "ingredients_text"], {}, {}, "test",
            )
            plan_id = self.db.add_recipe_meal_plan_item(
                "complete_meal", "Synthetic roast", source_id
            )
            before_revoke = api.shopping_meal_sources([plan_id])[0]
            self.assertIn("carrots", before_revoke["text"])
            self.assertTrue(before_revoke["url"].endswith(f"/{source_id}"))

        with AsUser(self.owner):
            self.assertEqual("Owner note", self.store.cooking_note("meal", source_id))
            self.assertEqual("2 carrots\n1 onion", self.db.get_recipe_complete_meal(source_id)["ingredients_text"])
            kitchen_connector.revoke_recipe_share(
                {"recipe_id": source_id, "recipient_email": "pilot@example.com"}
            )

        with AsUser(self.pilot):
            self.assertIsNone(self.db.get_recipe_complete_meal(source_id))
            with self.assertRaises(ToolError):
                kitchen_connector.get_recipe({"recipe_id": source_id})
            after_revoke = api.shopping_meal_sources([plan_id])[0]
            self.assertEqual("", after_revoke["text"])
            self.assertEqual("", after_revoke["url"])
            variation = self.db.get_recipe_complete_meal(variation_id)
            self.assertEqual("Pilot roast", variation["edited_title"])
            self.assertEqual("3 carrots", variation["edited_ingredients_text"])
            self.assertEqual("Pilot roast", kitchen_connector.get_recipe({"recipe_id": variation_id})["title"])
            self.assertEqual("Owner", self.store.lineage("meal", variation_id)["parent_owner_name"])
            self.assertFalse(self.store.lineage("meal", variation_id)["parent_visible"])
            self.assertEqual(2, len(recipe_changes.history(self.db, variation_id)))
            self.assertEqual("", self.store.cooking_note("meal", source_id))


if __name__ == "__main__":
    unittest.main()
