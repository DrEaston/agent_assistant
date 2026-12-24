"""Studio #374 direct-share copying and Kitchen-pilot share preservation."""

import secrets
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.onboarding import Consent
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio374SharedRecipeCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "shared-copy.db"))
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
                "Shared soup", "water", "simmer", "private"
            )
            self.assertTrue(self.db.share_recipe("meal", self.recipe, self.cook))
        finally:
            reset_current_user_id(token)

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _client(self):
        import api

        token = secrets.token_urlsafe(16)
        self.db.create_session(
            self.cook, api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client = TestClient(api.app, follow_redirects=False)
        client.cookies.set(api.SESSION_COOKIE_NAME, token)
        return client

    def test_maintenance_preserves_direct_share_to_kitchen_member(self):
        self.db.share_recipe_library_with_all_users()
        row = self.db.connect().execute(
            """SELECT share_source FROM recipe_shares
               WHERE recipe_kind='meal' AND recipe_id=? AND shared_with_user_id=?""",
            (self.recipe, self.cook),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual("direct", row["share_source"])

    def test_shared_cook_sees_make_my_copy_and_gets_independent_recipe(self):
        import api

        client = self._client()
        with patch.object(api, "db", self.db):
            page = client.get(f"/apps/recipes/meals/{self.recipe}/details")
            self.assertEqual(200, page.status_code)
            self.assertIn("Make my copy", page.text)
            copied = client.post(f"/apps/recipes/meals/{self.recipe}/variations")
        self.assertEqual(303, copied.status_code)
        copy_id = int(copied.headers["location"].rstrip("/").rsplit("/", 1)[-1])
        copy_row = self.db.get_recipe_complete_meal(copy_id)
        self.assertEqual(self.cook, copy_row["user_id"])
        token = set_current_user_id(self.cook)
        try:
            self.db.update_recipe_complete_meal_edits(copy_id, title="My soup")
        finally:
            reset_current_user_id(token)
        self.assertEqual("Shared soup", self.db.get_recipe_complete_meal(self.recipe)["title"])
        self.assertEqual(self.recipe, CookbookStore(self.db).lineage("meal", copy_id, self.cook)["parent_id"])


if __name__ == "__main__":
    unittest.main()
