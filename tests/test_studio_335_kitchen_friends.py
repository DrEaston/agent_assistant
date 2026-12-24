"""Studio #335 Kitchen friendships, private favorites, and explicit friend sharing."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.friends import FriendsError, KitchenFriends
from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class KitchenFriendsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "friends.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner <Cook>", "x")
        self.friend = self.db.create_user("friend@example.com", "Friend & Cook", "x")
        self.second = self.db.create_user("second@example.com", "Second friend", "x")
        self.unrelated = self.db.create_user("other@example.com", "Unrelated", "x")
        with AsUser(self.owner):
            self.meal = self.db.create_saved_recipe_meal("Private soup", "Onion", "Cook", "private")
            CookbookStore(self.db).sync()
        self.service = KitchenFriends(self.db)
        self.cookbook = CookbookStore(self.db)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def befriend(self, user_id):
        self.assertTrue(self.service.request_by_email(
            dict(self.db.get_user_by_id(user_id))["email"], self.owner
        ))
        self.assertTrue(self.service.accept(self.owner, user_id))

    def test_exact_email_requests_are_mutual_only_after_acceptance(self):
        self.assertFalse(self.service.request_by_email("missing@example.com", self.owner))
        self.assertFalse(self.service.request_by_email("owner@example.com", self.owner))
        self.assertTrue(self.service.request_by_email("FRIEND@example.com", self.owner))
        self.assertTrue(self.service.request_by_email("friend@example.com", self.owner))
        self.assertFalse(self.service.accept(self.friend, self.owner))
        self.assertTrue(self.service.accept(self.owner, self.friend))
        self.assertTrue(self.service.accepted(self.owner, self.friend))
        self.assertEqual("Friend & Cook", self.service.relationships(self.owner)["friends"][0]["name"])

    def test_daily_request_cap_blocks_members(self):
        self.service.DAILY_REQUEST_LIMIT = 1
        self.service.request_by_email("friend@example.com", self.owner)
        with self.assertRaisesRegex(FriendsError, "today's friend request limit"):
            self.service.request_by_email("second@example.com", self.owner)

    def test_decline_cancel_and_remove_enforce_the_correct_actor(self):
        self.service.request_by_email("friend@example.com", self.owner)
        self.assertFalse(self.service.cancel(self.owner, self.friend))
        self.assertTrue(self.service.decline(self.owner, self.friend))
        self.service.request_by_email("friend@example.com", self.owner)
        self.assertTrue(self.service.cancel(self.friend, self.owner))
        self.service.request_by_email("friend@example.com", self.owner)
        self.service.accept(self.owner, self.friend)
        self.assertTrue(self.service.remove(self.friend, self.owner))
        self.assertFalse(self.service.accepted(self.owner, self.friend))

    def test_friend_share_requires_owner_and_current_friendship(self):
        self.assertFalse(self.service.set_friend_share("meal", self.meal, True, self.friend))
        self.assertTrue(self.service.set_friend_share("meal", self.meal, True, self.owner))
        self.assertFalse(self.cookbook.can_view("meal", self.meal, self.friend))
        self.befriend(self.friend)
        self.befriend(self.second)
        self.assertTrue(self.cookbook.can_view("meal", self.meal, self.friend))
        self.assertTrue(self.cookbook.can_view("meal", self.meal, self.second))
        self.assertFalse(self.cookbook.can_view("meal", self.meal, self.unrelated))
        self.assertIn(self.meal, self.cookbook.visible_meal_ids(self.friend))
        self.service.remove(self.friend, self.owner)
        self.assertFalse(self.cookbook.can_view("meal", self.meal, self.friend))
        self.assertTrue(self.cookbook.can_view("meal", self.meal, self.second))
        self.service.set_friend_share("meal", self.meal, False, self.owner)
        self.assertFalse(self.cookbook.can_view("meal", self.meal, self.second))

    def test_favorite_is_private_and_stale_favorite_does_not_restore_access(self):
        self.befriend(self.friend)
        self.service.set_friend_share("meal", self.meal, True, self.owner)
        self.assertTrue(self.service.set_favorite(
            "meal", self.meal, True, self.friend, self.cookbook.can_view
        ))
        self.assertIn(self.meal, self.service.favorite_ids("meal", self.friend))
        self.assertNotIn(self.meal, self.service.favorite_ids("meal", self.owner))
        self.service.set_friend_share("meal", self.meal, False, self.owner)
        self.assertFalse(self.cookbook.can_view("meal", self.meal, self.friend))
        self.assertIn(self.meal, self.service.favorite_ids("meal", self.friend))

    def test_existing_direct_share_remains_after_friend_share_is_revoked(self):
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", self.meal, self.friend, "view"))
        self.befriend(self.friend)
        self.service.set_friend_share("meal", self.meal, True, self.owner)
        self.service.set_friend_share("meal", self.meal, False, self.owner)
        self.service.remove(self.friend, self.owner)
        self.assertTrue(self.cookbook.can_view("meal", self.meal, self.friend))

    def test_friend_recipe_list_includes_direct_shares_and_features_opt_in_first(self):
        with AsUser(self.owner):
            direct = self.db.create_saved_recipe_meal("Direct bread", "Flour", "Bake", "private")
            CookbookStore(self.db).sync()
            self.assertTrue(self.db.share_recipe("meal", direct, self.friend, "view"))
        self.befriend(self.friend)
        self.service.set_friend_share("meal", self.meal, True, self.owner)

        shared = self.service.friend_shared_meals(self.friend)

        self.assertEqual([self.meal, direct], [row["id"] for row in shared])
        self.assertEqual([True, False], [row["featured"] for row in shared])
        self.assertTrue(all(row["owner_name"] == "Owner <Cook>" for row in shared))

    def test_friend_recipe_list_deduplicates_direct_and_featured_share(self):
        with AsUser(self.owner):
            self.assertTrue(self.db.share_recipe("meal", self.meal, self.friend, "view"))
        self.befriend(self.friend)
        self.service.set_friend_share("meal", self.meal, True, self.owner)

        shared = self.service.friend_shared_meals(self.friend)

        self.assertEqual(1, len(shared))
        self.assertEqual(self.meal, shared[0]["id"])
        self.assertTrue(shared[0]["featured"])


if __name__ == "__main__":
    unittest.main()
