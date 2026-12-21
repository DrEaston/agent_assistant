"""Studio #319 public shared-recipe forks and privacy rules."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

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


class Studio319RecipeForkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "forks.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Source Cook", "x")
        self.cook = self.db.create_user("cook@example.com", "Fork Cook", "x")
        self.store = CookbookStore(self.db)
        self.shares = PublicRecipeShares(self.db)
        with AsUser(self.owner):
            self.source = self.db.create_saved_recipe_meal(
                "Synthetic roast", "2 carrots", "Roast gently", "private"
            )
            self.store.save_cooking_note("meal", self.source, "Private source note")
            self.token = self.shares.publish(self.source, "Source Kitchen")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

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

    def test_public_snapshot_fork_is_private_independent_and_copies_no_notes(self):
        snapshot, recipe_id = self.shares.resolve(self.token)
        with AsUser(self.cook):
            fork = self.store.copy_shared_meal(recipe_id, snapshot, "My synthetic roast")
            row = self.db.get_recipe_complete_meal(fork)
            self.assertEqual("My synthetic roast", row["title"])
            self.assertEqual("2 carrots", row["ingredients_text"])
            self.assertEqual("private", row["visibility"])
            self.assertEqual("", self.store.cooking_note("meal", fork))
            self.assertEqual(self.source, self.store.lineage("meal", fork)["parent_id"])
            self.db.update_recipe_complete_meal_edits(fork, title="Changed fork")
        with AsUser(self.owner):
            self.assertEqual("Synthetic roast", self.db.get_recipe_complete_meal(self.source)["title"])
            self.assertIsNone(self.db.get_recipe_complete_meal(fork))

    def test_signed_out_fork_action_returns_safely_through_login(self):
        import api

        client = TestClient(api.app, follow_redirects=False)
        with patch.object(api, "db", self.db):
            public = client.get(f"/recipes/shared/{self.token}")
            self.assertIn(f'/apps/recipes/fork/{self.token}', public.text)
            redirected = client.get(f"/apps/recipes/fork/{self.token}")
        self.assertEqual(303, redirected.status_code)
        self.assertEqual(f"/login?next=/apps/recipes/fork/{self.token}", redirected.headers["location"])

    def test_explicit_confirmation_creates_editable_fork_with_provenance(self):
        import api

        client = self._session_client(self.cook)
        with patch.object(api, "db", self.db):
            confirm = client.get(f"/apps/recipes/fork/{self.token}")
            self.assertEqual(200, confirm.status_code)
            self.assertIn("Save private editable version", confirm.text)
            saved = client.post(
                f"/apps/recipes/fork/{self.token}", data={"title": "Cook's version"}
            )
            self.assertEqual(303, saved.status_code)
            detail = client.get(saved.headers["location"])
        self.assertIn("Adapted from Source Cook", detail.text)
        self.assertIn(f"/recipes/shared/{self.token}", detail.text)

    def test_source_lists_only_public_active_forks_and_hides_private_creators(self):
        snapshot, recipe_id = self.shares.resolve(self.token)
        with AsUser(self.cook):
            private_fork = self.store.copy_shared_meal(recipe_id, snapshot, "Private fork")
        self.assertEqual([], self.shares.shared_forks(self.source))
        with AsUser(self.cook):
            public_fork = self.store.copy_shared_meal(recipe_id, snapshot, "Public fork")
            public_token = self.shares.publish(public_fork, "Chosen Public Name")
        forks = self.shares.shared_forks(self.source)
        self.assertEqual(["Public fork"], [item["title"] for item in forks])
        self.assertEqual("Chosen Public Name", forks[0]["creator"])
        self.assertNotIn("Fork Cook", repr(forks))
        with AsUser(self.cook):
            self.assertTrue(self.shares.revoke(public_fork))
        self.assertEqual([], self.shares.shared_forks(self.source))
        self.assertIsNotNone(private_fork)
        self.assertIsNone(self.shares.lookup(public_token))


if __name__ == "__main__":
    unittest.main()
