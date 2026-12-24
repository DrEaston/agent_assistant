"""Studio #376 unowned recipes are globally claimable but never promoted."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.friends import KitchenFriends
from apps.kitchen.onboarding import Consent
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio376UnownedRecipeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "unowned.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x", "admin")
        self.cook = self.db.create_user("cook@example.com", "Cook", "x")
        invitation = Invitations(self.db).create(
            "kitchen", "cook@example.com", "Cook", self.owner
        )
        Invitations(self.db).accept(invitation["token"], "cook@example.com", self.cook)
        Consent(self.db).accept(self.cook, True, True)
        token = set_current_user_id(self.owner)
        try:
            self.recipe = self.db.create_saved_recipe_meal(
                "Claimable soup", "water", "simmer", "private"
            )
        finally:
            reset_current_user_id(token)
        self.cookbook = CookbookStore(self.db)
        self.cookbook.sync()
        self.friends = KitchenFriends(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _release(self):
        self.db.connect().execute(
            """UPDATE recipe_maintenance
               SET maintainer_user_id=NULL, claim_eligible=1
               WHERE recipe_kind='meal' AND recipe_id=?""",
            (self.recipe,),
        )
        self.db._commit()

    def _befriend(self):
        self.friends.request_by_email("cook@example.com", self.owner)
        self.friends.accept(self.owner, self.cook)

    def test_unowned_recipe_is_visible_and_claimable_to_kitchen_member(self):
        self._release()

        self.assertTrue(self.cookbook.can_view("meal", self.recipe, self.cook))
        self.assertIn(self.recipe, self.cookbook.visible_meal_ids(self.cook))
        state = self.cookbook.meal_ranking_states(self.cook)[self.recipe]
        self.assertTrue(state["maintenance"]["can_claim"])

        self.cookbook.claim_maintenance("meal", self.recipe, self.cook)
        self.assertTrue(self.cookbook.can_view("meal", self.recipe, self.cook))

    def test_released_recipe_is_removed_from_shares_and_friends(self):
        self._befriend()
        token = set_current_user_id(self.owner)
        try:
            self.assertTrue(self.db.share_recipe("meal", self.recipe, self.cook))
        finally:
            reset_current_user_id(token)
        self.assertTrue(self.friends.set_friend_share("meal", self.recipe, True, self.owner))

        self._release()
        self.cookbook.sync()

        self.assertEqual([], self.friends.friend_shared_meals(self.cook))
        self.assertFalse(self.friends.set_friend_share("meal", self.recipe, True, self.owner))
        direct = self.db.connect().execute(
            """SELECT 1 FROM recipe_shares
               WHERE recipe_kind='meal' AND recipe_id=? AND shared_with_user_id=?""",
            (self.recipe, self.cook),
        ).fetchone()
        self.assertIsNone(direct)


if __name__ == "__main__":
    unittest.main()
