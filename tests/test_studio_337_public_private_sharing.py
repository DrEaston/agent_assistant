"""Studio #337: Kitchen presents public/private choices without breaking stable links."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.public_sharing import PublicRecipeShares
from apps.kitchen.cookbooks import CookbookStore
from database import Database, reset_current_user_id, set_current_user_id


class PublicPrivateSharingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "sharing.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        context = set_current_user_id(self.owner)
        try:
            self.recipe = self.db.create_saved_recipe_meal(
                "Synthetic soup", "1 carrot", "Simmer", visibility="private"
            )
        finally:
            reset_current_user_id(context)
        CookbookStore(self.db).sync()
        self.shares = PublicRecipeShares(self.db, secret_key="synthetic-secret")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_public_alias_uses_existing_stable_link_policy(self):
        self.assertTrue(self.shares.choose_cookbook_default("public", self.owner))
        first = self.shares.owner_state(self.recipe, self.owner)
        self.assertEqual("unlisted", first.cookbook_default)
        self.assertTrue(first.enabled_by_policy)

        self.assertTrue(self.shares.choose_recipe_sharing(
            self.recipe, "public", "Synthetic Cook", self.owner
        ))
        public = self.shares.owner_state(self.recipe, self.owner)
        self.assertEqual("unlisted", public.recipe_choice)
        self.assertTrue(public.active)
        self.assertIsNotNone(self.shares.lookup(public.token))

        self.assertTrue(self.shares.choose_recipe_sharing(
            self.recipe, "private", user_id=self.owner
        ))
        private = self.shares.owner_state(self.recipe, self.owner)
        self.assertEqual("private", private.recipe_choice)
        self.assertFalse(private.active)


if __name__ == "__main__":
    unittest.main()
