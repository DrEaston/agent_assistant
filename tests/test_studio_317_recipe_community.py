"""Studio #317 phase 1: community storage and authorization contract."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen.community import CommunityConflict, CommunityError, RecipeCommunity
from apps.kitchen.cookbooks import CookbookStore
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio317CommunityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "community.db")); self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "x")
        self.cook = self.db.create_user("cook@example.com", "Cook", "x")
        self.other = self.db.create_user("other@example.com", "Other", "x")
        self.token = set_current_user_id(self.owner)
        self.recipe_id = self.db.create_saved_recipe_meal("Soup", "1 carrot", "Simmer", "private")
        self.books = CookbookStore(self.db); self.books.sync()
        self.db.connect().execute(
            "INSERT INTO recipe_shares(recipe_kind,recipe_id,owner_user_id,shared_with_user_id) VALUES('meal',?,?,?)",
            (self.recipe_id, self.owner, self.cook),
        ); self.db._commit()
        self.community = RecipeCommunity(self.db, self.books)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()

    def test_schema_is_first_use_and_everything_defaults_private(self):
        self.assertFalse(self.db.connect().execute("SELECT 1 FROM sqlite_master WHERE name='recipe_author_tips'").fetchone())
        tip = self.community.create_tip("meal", self.recipe_id, "Add lemon", self.owner)
        proposal = self.community.create_proposal("meal", self.recipe_id, "ingredients_text", "1 carrot\n1 lemon", "Brighter", self.cook)
        self.assertEqual("private", tip["visibility"])
        self.assertEqual("private", proposal["visibility"])
        self.assertEqual({"tips": [], "proposals": []}, self.community.public_for_recipe("meal", self.recipe_id, True))

    def test_daily_proposal_and_reply_cap_blocks_member_but_not_owner(self):
        self.community.DAILY_LIMIT = 1
        proposal = self.community.create_proposal(
            "meal", self.recipe_id, "title", "Better soup", "Clearer", self.cook)
        with self.assertRaisesRegex(CommunityError, "today's community post limit"):
            self.community.add_reply("proposal", proposal["id"], "One more thought", self.cook)
        self.community.add_reply("proposal", proposal["id"], "Owner reply", self.owner)

    def test_owner_contributor_and_guessed_id_boundaries(self):
        with self.assertRaises(CommunityError): self.community.create_tip("meal", self.recipe_id, "No", self.cook)
        with self.assertRaises(CommunityError): self.community.create_proposal("meal", self.recipe_id, "title", "X", "Why", self.other)
        with self.assertRaises(CommunityError): self.community.proposal("improvement-guessed", self.cook)
        proposal = self.community.create_proposal("meal", self.recipe_id, "title", "Better soup", "Clearer", self.cook)
        with self.assertRaises(CommunityError): self.community.publish_proposal(proposal["id"], "public", self.other)
        with self.assertRaises(CommunityError): self.community.decide(proposal["id"], "accepted", "Yes", self.cook)

    def test_public_projection_is_allowlisted_and_revocable(self):
        tip = self.community.create_tip("meal", self.recipe_id, "Add <lemon>", self.owner)
        proposal = self.community.create_proposal("meal", self.recipe_id, "ingredients_text", "1 carrot\n1 lemon", "Bright", self.cook)
        self.community.set_tip_visibility(tip["id"], "public", self.owner)
        self.community.publish_proposal(proposal["id"], "public", self.cook)
        public = self.community.public_for_recipe("meal", self.recipe_id, True)
        self.assertEqual(["id", "text"], sorted(public["tips"][0]))
        self.assertNotIn("author_user_id", repr(public))
        self.assertEqual("Ingredients", public["proposals"][0]["field_label"])
        self.assertEqual("Community cook", public["proposals"][0]["attribution"])
        self.assertEqual({"support": 0, "tried": 0, "helped": 0}, public["proposals"][0]["counts"])
        self.assertEqual({"tips": [], "proposals": []}, self.community.public_for_recipe("meal", self.recipe_id, False))
        self.community.moderate("proposal", proposal["id"], self.owner)
        self.assertEqual([], self.community.public_for_recipe("meal", self.recipe_id, True)["proposals"])
        self.community.set_tip_visibility(tip["id"], "private", self.owner)
        self.assertEqual([], self.community.public_for_recipe("meal", self.recipe_id, True)["tips"])

    def test_one_current_reaction_and_reply_inherits_parent(self):
        proposal = self.community.create_proposal("meal", self.recipe_id, "instructions_text", "Simmer 20 minutes", "More exact", self.cook)
        self.community.react(proposal["id"], self.owner, endorsed=True, helped=False)
        updated = self.community.react(proposal["id"], self.owner, endorsed=False, helped=True)
        self.assertEqual({"endorsements": 0, "tried": 1, "helped": 1}, updated["counts"])
        self.assertTrue(self.community.add_reply("proposal", proposal["id"], "Thanks", self.owner).startswith("reply-"))
        with self.assertRaises(CommunityError): self.community.add_reply("proposal", proposal["id"], "No", self.other)

    def test_acceptance_is_attributed_reversible_and_stale_safe(self):
        proposal = self.community.create_proposal("meal", self.recipe_id, "ingredients_text", "2 carrots", "More carrots", self.cook)
        preview = self.community.preview_acceptance(proposal["id"], self.owner)
        self.assertFalse(preview["stale"]); self.assertTrue(preview["base"]["lines"])
        accepted = self.community.decide(proposal["id"], "accepted", "Tested well", self.owner)
        self.assertEqual("accepted", accepted["status"])
        self.assertEqual("2 carrots", self.db.get_recipe_complete_meal(self.recipe_id)["edited_ingredients_text"])
        log = self.db.get_recipe_change_log("meal", self.recipe_id)[0]
        self.assertIn("community:", log["model"])
        self.assertEqual({"ingredients_text": "1 carrot"}, __import__("json").loads(log["before_json"]))

        stale = self.community.create_proposal("meal", self.recipe_id, "instructions_text", "Boil", "Faster", self.cook)
        self.db.update_recipe_complete_meal_edits(self.recipe_id, title="Changed elsewhere")
        with self.assertRaises(CommunityConflict): self.community.decide(stale["id"], "accepted", "Okay", self.owner)
        self.assertEqual("open", self.community.proposal(stale["id"], self.owner)["status"])
        self.assertEqual("Simmer", self.db.get_recipe_complete_meal(self.recipe_id)["instructions_text"])

    def test_event_deduplication_and_preferences(self):
        self.community.set_notification_preference("digest", self.owner)
        self.assertTrue(self.community.record_event("proposal:one", "proposal", "one", self.owner))
        self.assertFalse(self.community.record_event("proposal:one", "proposal", "one", self.owner))
        row = self.db.connect().execute("SELECT delivery FROM recipe_community_notification_preferences").fetchone()
        self.assertEqual("digest", row["delivery"])

    def test_owner_notifications_respect_delivery_dedup_and_self_suppression(self):
        notifications = NotifyStore(self.db)
        pushed = []
        notifications.after_post = lambda: pushed.append(True)
        community = RecipeCommunity(self.db, self.books, notifications=notifications)

        proposal = community.create_proposal(
            "meal", self.recipe_id, "title", "Better soup", "Clearer", self.cook
        )
        items = notifications.posted(self.owner)
        self.assertEqual(1, len(items))
        self.assertEqual(f"/apps/recipes/meals/{self.recipe_id}#proposal-{proposal['id']}", items[0]["url"])
        self.assertEqual("Open the recipe to review and respond.", items[0]["body"])
        self.assertNotIn("Better soup", repr(items[0]))
        self.assertEqual([True], pushed)
        self.assertFalse(community.notify_contribution(
            "proposal", proposal["id"], "meal", self.recipe_id, self.cook
        ))

        community.set_notification_preference("digest", self.owner)
        second = community.create_proposal(
            "meal", self.recipe_id, "instructions_text", "Simmer slowly", "Gentler", self.cook
        )
        self.assertEqual([True], pushed)
        self.assertIn(f"proposal-{second['id']}", notifications.posted(self.owner)[0]["url"])
        community.set_notification_preference("off", self.owner)
        community.create_proposal("meal", self.recipe_id, "ingredients_text", "2 carrots", "More", self.cook)
        self.assertEqual([], notifications.posted(self.owner))

        self.assertFalse(community.notify_contribution("proposal", "self", "meal", self.recipe_id, self.owner))

    def test_removed_or_reassigned_contributions_leave_the_digest(self):
        notifications = NotifyStore(self.db)
        community = RecipeCommunity(self.db, self.books, notifications=notifications)
        community.set_notification_preference("digest", self.owner)
        proposal = community.create_proposal(
            "meal", self.recipe_id, "title", "Better soup", "Clearer", self.cook
        )
        self.assertEqual(1, len(notifications.posted(self.owner)))
        community.moderate("proposal", proposal["id"], self.owner)
        community.reconcile_notifications(self.owner)
        self.assertEqual([], notifications.posted(self.owner))

    def test_signed_in_projection_has_owner_controls_replies_and_counts(self):
        tip = self.community.create_tip("meal", self.recipe_id, "Add lemon", self.owner)
        proposal = self.community.create_proposal(
            "meal", self.recipe_id, "instructions_text", "Simmer 20 minutes", "More exact", self.cook
        )
        self.community.react(proposal["id"], self.owner, endorsed=True)
        self.community.add_reply("proposal", proposal["id"], "I will test this", self.owner)
        owner_view = self.community.signed_in_for_recipe("meal", self.recipe_id, self.owner)
        cook_view = self.community.signed_in_for_recipe("meal", self.recipe_id, self.cook)
        self.assertTrue(owner_view["is_owner"])
        self.assertEqual(tip["id"], owner_view["tips"][0]["id"])
        self.assertEqual(1, owner_view["proposals"][0]["counts"]["endorsements"])
        self.assertEqual("I will test this", owner_view["proposals"][0]["replies"][0]["text"])
        self.assertFalse(cook_view["is_owner"])
        self.assertEqual([], cook_view["tips"])
        self.assertFalse(owner_view["proposals"][0]["acceptance"]["stale"])

    def test_bake_attachment_must_be_the_contributors_kept_recipe_post(self):
        class Bakes:
            def list_for_user(inner, kind, recipe_id, user_id):
                return [{"id": "bake-mine", "author_user_id": self.cook}]
        community = RecipeCommunity(self.db, self.books, bakes=Bakes())
        with self.assertRaises(CommunityError):
            community.create_proposal("meal", self.recipe_id, "title", "New", "Clearer", self.cook, "bake-guessed")
        proposal = community.create_proposal(
            "meal", self.recipe_id, "title", "New", "Clearer", self.cook, "bake-mine"
        )
        self.assertEqual("bake-mine", proposal["bake_post_id"])

    def test_complete_owner_and_contributor_compatibility_journey(self):
        """The final gate keeps the whole community workflow compatible."""
        notifications = NotifyStore(self.db)
        community = RecipeCommunity(self.db, self.books, notifications=notifications)

        private_tip = community.create_tip("meal", self.recipe_id, "Use a heavy pot", self.owner)
        public_tip = community.create_tip("meal", self.recipe_id, "Finish with lemon", self.owner)
        community.set_tip_visibility(public_tip["id"], "public", self.owner)
        proposal = community.create_proposal(
            "meal", self.recipe_id, "ingredients_text", "2 carrots", "A fuller soup", self.cook
        )
        self.assertEqual(1, len(notifications.posted(self.owner)))
        community.publish_proposal(proposal["id"], "public", self.cook)
        community.react(proposal["id"], self.owner, endorsed=True, helped=True)
        community.add_reply("proposal", proposal["id"], "I tested this", self.owner)

        before_vote = self.db.get_recipe_complete_meal(self.recipe_id)["edited_ingredients_text"]
        self.assertEqual("", before_vote)
        public = community.public_for_recipe("meal", self.recipe_id, True)
        self.assertEqual([public_tip["id"]], [tip["id"] for tip in public["tips"]])
        self.assertNotIn(private_tip["id"], repr(public))
        self.assertEqual({"support": 1, "tried": 1, "helped": 1}, public["proposals"][0]["counts"])
        self.assertEqual("I tested this", public["proposals"][0]["replies"][0]["text"])

        accepted = community.decide(proposal["id"], "accepted", "Worked well", self.owner)
        self.assertEqual("accepted", accepted["status"])
        self.assertEqual("2 carrots", self.db.get_recipe_complete_meal(self.recipe_id)["edited_ingredients_text"])
        history = self.db.get_recipe_change_log("meal", self.recipe_id)[0]
        self.assertEqual({"ingredients_text": "1 carrot"}, __import__("json").loads(history["before_json"]))

        stale = community.create_proposal(
            "meal", self.recipe_id, "instructions_text", "Boil briefly", "Faster", self.cook
        )
        self.db.update_recipe_complete_meal_edits(self.recipe_id, title="Soup, revised")
        with self.assertRaises(CommunityConflict):
            community.decide(stale["id"], "accepted", "Try it", self.owner)
        self.assertEqual("open", community.proposal(stale["id"], self.owner)["status"])

        declined = community.create_proposal(
            "meal", self.recipe_id, "title", "Carrot bowl", "Shorter", self.cook
        )
        self.assertEqual("declined", community.decide(
            declined["id"], "declined", "Keep the current name", self.owner
        )["status"])
        community.set_notification_preference("digest", self.owner)
        community.set_notification_preference("off", self.owner)
        self.assertEqual([], notifications.posted(self.owner))
        self.assertEqual({"tips": [], "proposals": []}, community.public_for_recipe(
            "meal", self.recipe_id, False
        ))


if __name__ == "__main__": unittest.main()
