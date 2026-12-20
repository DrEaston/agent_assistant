"""Studio #313 stable-token and explicit sharing policy."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.public_sharing import PublicRecipeShares
from database import Database, reset_current_user_id, set_current_user_id


class StableRecipePolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "stable-links.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.other = self.db.create_user("other@example.com", "Other", "x")
        context = set_current_user_id(self.owner)
        try:
            self.recipe_id = self.db.create_saved_recipe_meal(
                "Synthetic stew", "2 carrots", "Simmer until tender", "private",
            )
        finally:
            reset_current_user_id(context)
        CookbookStore(self.db).sync()
        self.shares = PublicRecipeShares(self.db, secret_key="synthetic-secret")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_opt_in_is_explicit_and_lazy_then_repeat_returns_exact_token(self):
        initial = self.shares.owner_state(self.recipe_id, self.owner)
        self.assertEqual("private", initial.cookbook_default)
        self.assertFalse(initial.enabled_by_policy)
        self.assertIsNone(self.shares.enable(self.recipe_id, user_id=self.owner))
        self.assertIsNone(self.db.connect().execute(
            "SELECT 1 FROM recipe_public_shares WHERE recipe_id = ?", (self.recipe_id,)
        ).fetchone())

        self.assertTrue(self.shares.set_cookbook_preference("unlisted", 1, self.owner))
        token = self.shares.enable(self.recipe_id, "Synthetic Cook", self.owner)
        self.assertEqual(token, self.shares.enable(self.recipe_id, "Changed attribution", self.owner))
        row = self.db.connect().execute(
            "SELECT token_hash, encrypted_token, snapshot_json FROM recipe_public_shares WHERE recipe_id = ?",
            (self.recipe_id,),
        ).fetchone()
        self.assertNotIn(token, tuple(row))
        self.assertEqual("Synthetic Cook", self.shares.lookup(token).attribution)

    def test_private_edit_does_not_refresh_snapshot_but_explicit_update_keeps_url(self):
        self.shares.set_recipe_override(self.recipe_id, "unlisted", self.owner)
        token = self.shares.enable(self.recipe_id, user_id=self.owner)
        context = set_current_user_id(self.owner)
        try:
            self.db.update_recipe_complete_meal_edits(self.recipe_id, title="Edited privately")
        finally:
            reset_current_user_id(context)
        self.assertEqual("Synthetic stew", self.shares.lookup(token).title)
        self.assertTrue(self.shares.update_snapshot(self.recipe_id, user_id=self.owner))
        self.assertEqual("Edited privately", self.shares.lookup(token).title)
        self.assertEqual(token, self.shares.owner_state(self.recipe_id, self.owner).token)

    def test_disable_reenable_and_intentional_replace_are_distinct(self):
        self.shares.set_recipe_override(self.recipe_id, "unlisted", self.owner)
        original = self.shares.enable(self.recipe_id, user_id=self.owner)
        self.assertTrue(self.shares.revoke(self.recipe_id, self.owner))
        self.assertIsNone(self.shares.lookup(original))
        self.assertEqual(original, self.shares.enable(self.recipe_id, user_id=self.owner))
        replacement = self.shares.replace_link(self.recipe_id, user_id=self.owner)
        self.assertNotEqual(original, replacement)
        self.assertIsNone(self.shares.lookup(original))
        self.assertIsNotNone(self.shares.lookup(replacement))

    def test_owner_isolation_and_override_precedence(self):
        self.assertFalse(self.shares.set_cookbook_preference("unlisted", 0, self.owner))
        self.assertFalse(self.shares.set_recipe_override(self.recipe_id, "unlisted", self.other))
        self.assertIsNone(self.shares.owner_state(self.recipe_id, self.other))
        self.shares.set_cookbook_preference("unlisted", 1, self.owner)
        self.shares.set_recipe_override(self.recipe_id, "private", self.owner)
        self.assertFalse(self.shares.owner_state(self.recipe_id, self.owner).enabled_by_policy)

    def test_incomplete_recipe_is_ineligible_even_after_opt_in(self):
        context = set_current_user_id(self.owner)
        try:
            incomplete_id = self.db.create_saved_recipe_meal(
                "Synthetic placeholder", "", "Not ready", "private",
            )
        finally:
            reset_current_user_id(context)
        self.shares.set_cookbook_preference("unlisted", 1, self.owner)
        self.assertFalse(self.shares.owner_state(incomplete_id, self.owner).eligible)
        self.assertIsNone(self.shares.enable(incomplete_id, user_id=self.owner))

    def test_missing_or_wrong_key_and_legacy_row_fail_closed_without_rotation(self):
        self.shares.set_recipe_override(self.recipe_id, "unlisted", self.owner)
        self.assertIsNone(PublicRecipeShares(self.db, secret_key="").enable(self.recipe_id, user_id=self.owner))
        token = self.shares.replace_link(self.recipe_id, user_id=self.owner)
        wrong_key = PublicRecipeShares(self.db, secret_key="wrong")
        self.assertIsNone(wrong_key.enable(self.recipe_id, user_id=self.owner))
        self.assertTrue(wrong_key.owner_state(self.recipe_id, self.owner).legacy)
        self.assertIsNotNone(self.shares.lookup(token))

        self.db.connect().execute(
            "UPDATE recipe_public_shares SET encrypted_token = NULL WHERE recipe_id = ?", (self.recipe_id,)
        )
        self.db._commit()
        fingerprint = self.db.connect().execute(
            "SELECT token_hash FROM recipe_public_shares WHERE recipe_id = ?", (self.recipe_id,)
        ).fetchone()["token_hash"]
        self.assertIsNone(self.shares.enable(self.recipe_id, user_id=self.owner))
        self.assertEqual(fingerprint, self.db.connect().execute(
            "SELECT token_hash FROM recipe_public_shares WHERE recipe_id = ?", (self.recipe_id,)
        ).fetchone()["token_hash"])
        self.assertTrue(self.shares.owner_state(self.recipe_id, self.owner).legacy)


if __name__ == "__main__":
    unittest.main()
