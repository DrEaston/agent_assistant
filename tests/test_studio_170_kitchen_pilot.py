"""Studio #170 Kitchen pilot membership, isolation, navigation, and removal."""

import secrets
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient


class Studio170KitchenPilotTests(unittest.TestCase):
    def setUp(self):
        import api

        from apps.kitchen import connector
        from apps.kitchen.shopping import router as shopping
        from core.invitations import Invitations
        from database import Database

        self.api = api
        self.old_db = api.db
        self.old_shopping = dict(shopping._state)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio170.db"))
        self.db.init()
        api.db = self.db
        shopping.configure(
            self.db,
            meal_sources=api.shopping_meal_sources,
            pending_meals=api.shopping_pending_meals,
            component_sources=api.shopping_component_sources,
        )
        self.connector = connector
        self.invites = Invitations(api.db)
        suffix = uuid.uuid4().hex[:8]
        self.admin = self.db.create_user(f"owner-{suffix}@example.com", "Owner", "x", "admin")
        self.cook = self.db.create_user(f"cook-{suffix}@example.com", "Cook", "x")
        made = self.invites.create("kitchen", f"cook-{suffix}@example.com", "Cook", self.admin)
        self.invites.accept(made["token"], f"cook-{suffix}@example.com", self.cook)

    def tearDown(self):
        from apps.kitchen.shopping import router as shopping

        self.api.db = self.old_db
        shopping._state.update(self.old_shopping)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def signed_in(self):
        client = TestClient(self.api.app)
        token = secrets.token_urlsafe(16)
        self.db.create_session(
            self.cook,
            self.api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_studio_170_kitchen_member_has_empty_cookbook_and_only_kitchen_navigation(self):
        from apps.kitchen.onboarding import Consent
        from database import reset_current_user_id, set_current_user_id

        private_title = f"Private recipe {uuid.uuid4().hex}"
        token = set_current_user_id(self.admin)
        try:
            private_id = self.db.create_saved_recipe_meal(private_title, "water", "stir")
        finally:
            reset_current_user_id(token)
        Consent(self.db).accept(self.cook, True, True)
        client = self.signed_in()
        page = client.get("/apps/recipes/library")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(private_title, page.text)
        search = client.get(f"/apps/recipes/library/search?q={private_title}")
        self.assertEqual(search.status_code, 200)
        self.assertIn("application/json", search.headers.get("content-type", ""), search.text[:500])
        self.assertNotIn(private_id, search.json()["ids"])
        self.assertIn('data-app="kitchen"', page.text)
        self.assertNotIn('data-app="today"', page.text)
        self.assertNotIn('data-app="assistant"', page.text)
        blocked = client.get("/apps/assistant", follow_redirects=False)
        self.assertEqual(blocked.status_code, 303)
        self.assertEqual(blocked.headers["location"], "/apps/recipes")

    def test_studio_170_kitchen_deactivation_revokes_shares_sessions_and_connector(self):
        from core.connector.tools import ToolError
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(self.admin)
        try:
            recipe_id = self.db.create_saved_recipe_meal("Owner-only synthetic", "water", "stir")
            self.assertTrue(self.db.share_recipe("meal", recipe_id, self.cook, "view"))
        finally:
            reset_current_user_id(token)

        client = self.signed_in()
        membership = next(row for row in self.invites.list()["memberships"] if row["user_id"] == self.cook)
        self.invites.deactivate(membership["id"])
        self.assertEqual([], list(self.db.get_recipe_shares("meal", recipe_id)))
        self.assertEqual(client.get("/apps/recipes", follow_redirects=False).status_code, 303)
        tools = self.connector.tools()
        self.assertEqual([], tools.list({"id": self.cook}))
        with self.assertRaisesRegex(ToolError, "no longer has Kitchen access"):
            tools.call("kitchen_search_recipes", {"query": ""}, {"id": self.cook})


if __name__ == "__main__":
    unittest.main()
