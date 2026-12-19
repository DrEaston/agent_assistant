"""Studio #260 portable recipe collection and safe handoff gate."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.portable_recipes import FORMAT, PortableRecipeError, PortableRecipes
from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio260PortableRecipesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "portable.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Original Cook", "x")
        self.recipient = self.db.create_user("recipient@example.test", "Receiving Cook", "x")
        self.portable = PortableRecipes(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_owned_collection_excludes_shares_notes_and_account_data(self):
        with AsUser(self.owner):
            owned = self.db.create_saved_recipe_meal("Synthetic soup", "water", "warm", "private")
            shared = self.db.create_saved_recipe_meal("Shared pie", "flour", "bake", "private")
            CookbookStore(self.db).save_cooking_note("meal", owned, "private marker")
            self.db.share_recipe("meal", shared, self.recipient, "view")
            bundle = self.portable.export_collection([owned])
        self.assertEqual(FORMAT, bundle["format"])
        self.assertEqual(1, bundle["version"])
        self.assertEqual(["Synthetic soup"], [row["title"] for row in bundle["recipes"]])
        serialized = json.dumps(bundle)
        self.assertNotIn("private marker", serialized)
        self.assertNotIn("example.test", serialized)
        with AsUser(self.recipient):
            with self.assertRaisesRegex(PortableRecipeError, "belong"):
                self.portable.export_collection([shared])

    def test_import_is_private_non_overwriting_idempotent_and_keeps_attribution(self):
        with AsUser(self.owner):
            source = self.db.create_saved_recipe_meal("Synthetic curry", "beans", "simmer", "private")
            bundle = self.portable.export_collection([source])
        with AsUser(self.recipient):
            existing = self.db.create_saved_recipe_meal("Synthetic curry", "tofu", "roast", "private")
            result = self.portable.import_collection(bundle)
            imported = result["imported"][0]
            self.assertEqual("Synthetic curry (imported)", imported["title"])
            self.assertEqual("tofu", self.db.get_recipe_complete_meal(existing)["ingredients_text"])
            row = self.db.get_recipe_complete_meal(imported["recipe_id"])
            self.assertEqual("private", row["visibility"])
            self.assertEqual("Original Cook", self.portable.attribution(imported["recipe_id"])["author"])
            again = self.portable.import_collection(bundle)
            self.assertEqual([], again["imported"])
            self.assertEqual("already_imported", again["skipped"][0]["outcome"])
            reexport = self.portable.export_collection([imported["recipe_id"]])
            self.assertEqual("Original Cook", reexport["recipes"][0]["attribution"]["author"])

    def test_malformed_bundle_has_explicit_error_and_no_partial_import(self):
        good_id = "11111111-1111-4111-8111-111111111111"
        payload = {"format": FORMAT, "version": 1, "recipes": [
            {"id": good_id, "title": "Would be valid", "ingredients": "x", "instructions": "y",
             "attribution": {"author": "Synthetic Cook", "source_author": None}},
            {"id": "not-a-uuid", "title": "Broken", "ingredients": "x", "instructions": "y",
             "attribution": {"author": "Synthetic Cook", "source_author": None}},
        ]}
        with AsUser(self.recipient):
            before = list(self.db.get_recipe_complete_meals())
            with self.assertRaisesRegex(PortableRecipeError, "UUID"):
                self.portable.import_collection(payload)
            self.assertEqual(before, list(self.db.get_recipe_complete_meals()))
            with self.assertRaisesRegex(PortableRecipeError, "valid JSON"):
                self.portable.import_collection("not json")
            payload["recipes"][1] = dict(payload["recipes"][0])
            with self.assertRaisesRegex(PortableRecipeError, "Duplicate recipe id"):
                self.portable.import_collection(payload)


if __name__ == "__main__":
    unittest.main()
