"""Studio #309 public recipe share policy."""

import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.public_sharing import PublicRecipeShares
from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio309PublicRecipeSharingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "public-sharing.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.recipient = self.db.create_user("recipient@example.com", "Recipient", "x")
        with AsUser(self.owner):
            self.recipe_id = self.db.create_saved_recipe_meal(
                "Synthetic sourdough", "Yield: 2\n500 g flour\nPrivate-looking ingredient",
                "Prep time: 30 minutes\nCook time: 1 hour\nBake it", "private",
            )
            CookbookStore(self.db).save_cooking_note("meal", self.recipe_id, "Never publish this note")
        self.shares = PublicRecipeShares(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_private_by_default_and_only_owner_can_preview_or_publish(self):
        self.assertIsNone(self.shares.lookup(str(self.recipe_id)))
        self.assertIsNone(self.shares.lookup("guessed-token-that-is-long-enough-123456789"))
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.preview(self.recipe_id, "By Recipient"))
            self.assertIsNone(self.shares.publish(self.recipe_id, "By Recipient"))
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", self.recipe_id, self.recipient, "view"))
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.publish(self.recipe_id, "By Recipient"))

    def test_token_is_hashed_and_snapshot_is_immutable_and_allowlisted(self):
        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Shared by Synthetic Cook")
            self.assertTrue(token)
            stored = self.db.connect().execute(
                "SELECT * FROM recipe_public_shares WHERE recipe_id = ?", (self.recipe_id,)
            ).fetchone()
            self.assertNotEqual(token, stored["token_hash"])
            self.assertNotIn(token, stored["snapshot_json"])
            self.assertNotIn("Never publish this note", stored["snapshot_json"])
            self.db.update_recipe_complete_meal_edits(
                self.recipe_id, title="Privately edited title", ingredients_text="Secret edit"
            )
        snapshot = self.shares.lookup(token)
        self.assertEqual("Synthetic sourdough", snapshot.title)
        self.assertIn("500 g flour", snapshot.ingredients)
        self.assertEqual("2", snapshot.yield_text)
        self.assertEqual("30 minutes", snapshot.prep_time)
        self.assertEqual("1 hour", snapshot.cook_time)
        self.assertEqual("Shared by Synthetic Cook", snapshot.attribution)
        self.assertEqual(
            {"title", "ingredients", "instructions", "yield_text", "prep_time", "cook_time", "attribution"},
            set(snapshot.__dataclass_fields__),
        )
        with self.assertRaises(FrozenInstanceError):
            snapshot.title = "Changed"

    def test_replace_and_revoke_immediately_invalidate_old_tokens(self):
        with AsUser(self.owner):
            first = self.shares.publish(self.recipe_id, "First attribution")
            second = self.shares.publish(self.recipe_id, "Second attribution")
            self.assertNotEqual(first, second)
            self.assertIsNone(self.shares.lookup(first))
            self.assertEqual("Second attribution", self.shares.lookup(second).attribution)
            self.assertTrue(self.shares.revoke(self.recipe_id))
            self.assertFalse(self.shares.revoke(self.recipe_id))
            self.assertIsNone(self.shares.lookup(second))

    def test_non_owner_cannot_replace_or_revoke_an_owner_link(self):
        with AsUser(self.owner):
            token = self.shares.publish(self.recipe_id, "Owner approved")
        with AsUser(self.recipient):
            self.assertIsNone(self.shares.publish(self.recipe_id, "Cross-account attempt"))
            self.assertFalse(self.shares.revoke(self.recipe_id))
        self.assertEqual("Owner approved", self.shares.lookup(token).attribution)


if __name__ == "__main__":
    unittest.main()
