"""Studio #236 phase 0: an invited Kitchen cook tries every Kitchen address and tool with the owner's ids.

Made-up accounts only. The owner keeps a private recipe (with its meal parts), a meal-plan entry, a shopping list
with a typed-in item and a cooking note. A second person, invited into Kitchen only, then tries each page, form and
connector tool that takes an id, using the owner's ids. Nothing the owner wrote may show up in any answer, and the
owner's things must be exactly as they were afterwards. The findings are in docs/kitchen_beta_isolation_review.md.
"""

import secrets
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

SECRET = "zqx-owner-saffron"


class Studio236KitchenIsolationProbe(unittest.TestCase):
    def setUp(self):
        import api

        from apps.kitchen import connector
        from apps.kitchen.cookbooks import CookbookStore
        from apps.kitchen.shopping import router as shopping
        from core.invitations import Invitations
        from database import Database, reset_current_user_id, set_current_user_id

        self.api = api
        self.old_db = api.db
        self.old_shopping = dict(shopping._state)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio236.db"))
        self.db.init()
        api.db = self.db
        shopping.configure(
            self.db,
            meal_sources=api.shopping_meal_sources,
            pending_meals=api.shopping_pending_meals,
            component_sources=api.shopping_component_sources,
        )
        # Thanksgiving is archived and its planner store may belong to another test's closed database.
        shopping._state["thanksgiving"] = lambda: (None, [])
        self.shopping = shopping
        self.connector = connector
        suffix = uuid.uuid4().hex[:8]
        self.owner = self.db.create_user(f"owner-{suffix}@example.com", "Owner", "x", "admin")
        self.cook = self.db.create_user(f"cook-{suffix}@example.com", "Cook", "x")
        self.cook_email = f"cook-{suffix}@example.com"
        invites = Invitations(self.db)
        made = invites.create("kitchen", self.cook_email, "Cook", self.owner)
        invites.accept(made["token"], self.cook_email, self.cook)
        # Past Kitchen's privacy and terms step (#257), as a real tester would be. Without it every page below only
        # reaches the "accept the terms first" redirect, and the probe proves nothing about Kitchen itself.
        from apps.kitchen.onboarding import Consent
        Consent(self.db).accept(self.cook, True, True)

        token = set_current_user_id(self.owner)
        try:
            self.meal_id = self.db.create_saved_recipe_meal(
                f"Owner stew {SECRET}", f"1 pinch {SECRET}", f"Stir the {SECRET}", visibility="private")
            self.db.replace_recipe_components_for_meal(self.meal_id, [
                {"title": f"Owner sauce {SECRET}", "component_type": "sauce",
                 "ingredients_text": f"2 tbsp {SECRET}", "instructions_text": f"Whisk {SECRET}"}])
            self.component_id = self.db.get_recipe_components()[0]["id"]
            self.plan_item_id = self.db.add_recipe_meal_plan_item("complete_meal", f"Owner stew {SECRET}",
                                                                  source_id=self.meal_id)
            self.list_id = shopping.store().create_list(f"Owner list {SECRET}", [self.plan_item_id])
            shopping.store().add_extra(self.list_id, f"owner extra {SECRET}")
            self.extra_id = shopping.store().get_extras(self.list_id)[0]["id"]
            CookbookStore(self.db).save_cooking_note("meal", self.meal_id, f"owner note {SECRET}")
            self.before = self.owner_snapshot()
        finally:
            reset_current_user_id(token)

    def tearDown(self):
        self.api.db = self.old_db
        self.shopping._state.update(self.old_shopping)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers

    def owner_snapshot(self):
        """Everything of the owner's that the cook might reach, read as the owner."""
        from apps.kitchen.cookbooks import CookbookStore

        store = self.shopping.store()
        grocery = dict(store.get_list(self.list_id))
        meal = dict(self.db.get_recipe_complete_meal(self.meal_id))
        component = dict(self.db.get_recipe_component(self.component_id))
        return {
            "list": {k: grocery.get(k) for k in ("title", "status", "meal_plan_item_ids_json", "items_json")},
            "extras": sorted(e["text"] for e in store.get_extras(self.list_id)),
            "checked": sorted(store.get_checked(self.list_id)),
            "meal": {k: meal.get(k) for k in ("title", "ingredients_text", "instructions_text", "edited_title",
                                               "edited_ingredients_text", "edited_instructions_text", "visibility")},
            "component": {k: component.get(k) for k in ("title", "ingredients_text", "instructions_text")},
            "plan_items": sorted((r["id"], r["status"]) for r in self.db.get_recipe_meal_plan_items("pending")),
            "note": CookbookStore(self.db).cooking_note("meal", self.meal_id),
            "shares": sorted(tuple(dict(r).values()) for r in self.db.get_recipe_shares("meal", self.meal_id)),
            "favorites": self.raw("SELECT recipe_kind, recipe_id, user_id FROM recipe_favorites"),
            "change_log": self.raw("SELECT id, user_id FROM recipe_change_log"),
        }

    def raw(self, sql):
        conn = self.db.connect()
        try:
            return sorted(tuple(row) for row in conn.execute(sql).fetchall())
        finally:
            self.db.close()

    def as_owner(self, fn):
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(self.owner)
        try:
            return fn()
        finally:
            reset_current_user_id(token)

    def cook_client(self):
        return self.client_for(self.cook)

    def assert_no_leak(self, label, text):
        self.assertNotIn(SECRET, text or "", f"{label} showed the owner's data to the invited cook")

    def assert_owner_unchanged(self, label):
        self.assertEqual(self.before, self.as_owner(self.owner_snapshot),
                         f"{label} changed the owner's Kitchen data")

    def client_for(self, user_id):
        # The owner's pages must work outright; the cook's may refuse, but never with a server error.
        client = TestClient(self.api.app, raise_server_exceptions=user_id == self.owner)
        token = secrets.token_urlsafe(16)
        self.db.create_session(user_id, self.api.hash_session_token(token),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    # ------------------------------------------------------------------ the probe can see a leak

    def test_studio_236_control_owner_sees_their_own_things(self):
        """If the owner can't see the marker either, the checks below would pass for the wrong reason."""
        from database import reset_current_user_id, set_current_user_id

        self.assertIn(SECRET, repr(self.before))
        self.assertIn(SECRET, self.before["note"])
        self.assertTrue(self.before["plan_items"])
        client = self.client_for(self.owner)
        for url in (f"/apps/recipes/meals/{self.meal_id}", f"/apps/recipes/grocery-lists/{self.list_id}"):
            with self.subTest(url=url):
                answer = client.get(url)
                self.assertEqual(answer.status_code, 200, url)
                self.assertIn(SECRET, answer.text, url)
        token = set_current_user_id(self.owner)
        try:
            tools = self.connector.tools()
            got = tools.call("kitchen_get_shopping_list", {"list_id": self.list_id}, {"id": self.owner})
            recipe = tools.call("kitchen_get_recipe", {"recipe_id": self.meal_id}, {"id": self.owner})
        finally:
            reset_current_user_id(token)
        self.assertIn(SECRET, repr(got))
        self.assertIn(SECRET, repr(recipe))

    def test_studio_236_control_cook_reaches_kitchen_not_the_terms_step(self):
        """The cook's pages and forms below reach Kitchen's own handlers, not the privacy and terms gate."""
        client = self.cook_client()
        page = client.get("/apps/recipes", follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("/welcome", str(page.url))
        made = client.post("/apps/recipes/grocery-lists/create", data={"title": "cook's own list"},
                           follow_redirects=False)
        self.assertNotEqual(made.status_code, 403, "the cook's forms are still stopped at the terms step")

    # ------------------------------------------------------------------ pages and forms

    def test_studio_236_cook_pages_with_owner_ids_show_nothing_of_the_owner(self):
        client = self.cook_client()
        m, c, g = self.meal_id, self.component_id, self.list_id
        pages = [
            "/apps/recipes", "/apps/recipes/plan", "/apps/recipes/library", "/apps/recipes/classic",
            "/apps/recipes/create-meal", "/apps/recipes/manage", "/apps/recipes/import",
            f"/apps/recipes/meals/{m}", f"/apps/recipes/meals/{m}/details", f"/apps/recipes/components/{c}",
            "/apps/recipes/grocery-lists", "/apps/recipes/grocery-lists/new",
            f"/apps/recipes/grocery-lists/{g}", f"/apps/recipes/grocery-lists/{g}/state",
            "/internal/kitchen/library", f"/internal/kitchen/library/{m}",
            f"/internal/kitchen/lists/{g}/linked",
        ]
        for url in pages:
            with self.subTest(url=url):
                answer = client.get(url, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)

    def test_studio_236_cook_forms_with_owner_ids_change_nothing_of_the_owner(self):
        client = self.cook_client()
        m, c, g, p, e = self.meal_id, self.component_id, self.list_id, self.plan_item_id, self.extra_id
        base = "/apps/recipes/grocery-lists"
        forms = [
            (f"/apps/recipes/meals/{m}/cooking-note", {"note": "cook was here"}),
            (f"/apps/recipes/meals/{m}/variations", {"title": "cook copy"}),
            (f"/apps/recipes/meals/{m}/ingredient-sections/save", {"sections_json": "[]"}),
            (f"/apps/recipes/components/{c}/ingredient-sections/save", {"sections_json": "[]"}),
            (f"/apps/recipes/meal-plan/meals/{m}/add", {}),
            (f"/apps/recipes/meals/{m}/favorite", {}),
            (f"/apps/recipes/meals/{m}/favorite/delete", {}),
            (f"/apps/recipes/meals/{m}/share", {"email": self.cook_email, "permission": "edit"}),
            (f"/apps/recipes/meals/{m}/shares/{self.owner}/delete", {}),
            (f"/apps/recipes/components/{c}/share", {"email": self.cook_email, "permission": "edit"}),
            (f"/apps/recipes/components/{c}/shares/{self.owner}/delete", {}),
            ("/apps/recipes/meal-plan/components/add", {"component_ids": str(c), "component_id": str(c)}),
            (f"/apps/recipes/meal-plan/{p}/remove", {}),
            (f"/apps/recipes/meal-plan/{p}/cooked", {}),
            (f"/api/recipes/meals/{m}/share", {"email": self.cook_email, "permission": "edit"}),
            (f"/api/recipes/components/{c}/share", {"email": self.cook_email, "permission": "edit"}),
            (f"{base}/{g}/check", {"key": "anything", "done": "1"}),
            (f"{base}/{g}/pantry", {"key": "anything", "have": "1"}),
            (f"{base}/{g}/extras/add", {"text": "cook extra"}),
            (f"{base}/{g}/extras/{e}/delete", {}),
            (f"{base}/{g}/linked/remove", {"key": "anything"}),
            (f"{base}/{g}/meals/add", {"pick": f"meal:{p}"}),
            (f"{base}/{g}/meals/{p}/remove", {}),
            (f"{base}/{g}/dishes/remove", {"key": "1:"}),
            (f"{base}/{g}/rename", {"title": "cook renamed"}),
            (f"{base}/{g}/done", {}),
            (f"{base}/{g}/reopen", {}),
            (f"{base}/{g}/delete", {}),
            (f"{base}/create", {"picked": "1", "meal_id": str(p), "title": "cook list"}),
        ]
        for url, data in forms:
            with self.subTest(url=url):
                answer = client.post(url, data=data, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)
                self.assert_owner_unchanged(url)

    def test_studio_236_cook_cannot_remove_or_cook_the_owners_meal_plan_entry(self):
        """Found by this probe on Dec 17: removing a meal-plan entry by number didn't check whose it was."""
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(self.cook)
        try:
            self.assertEqual(self.db.remove_recipe_meal_plan_item(self.plan_item_id), 0)
            self.db.mark_recipe_meal_plan_item_cooked(self.plan_item_id)
        finally:
            reset_current_user_id(token)
        self.assert_owner_unchanged("the cook removing or cooking the owner's meal-plan entry")
        self.assertEqual(self.as_owner(lambda: self.db.remove_recipe_meal_plan_item(self.plan_item_id)), 1,
                         "the owner can still remove their own entry")

    def test_studio_236_cook_shopping_preview_cannot_read_owner_meal_parts(self):
        client = self.cook_client()
        answer = client.post("/apps/recipes/grocery-lists/preview", json={"component_ids": [self.component_id]})
        self.assertLess(answer.status_code, 500)
        self.assert_no_leak("shopping preview", answer.text)
        for url in ("/apps/recipes/components/analyze", "/apps/recipes/components/amounts/analyze"):
            with self.subTest(url=url):
                answer = client.post(url, json={"component_ids": [self.component_id]})
                self.assert_no_leak(url, answer.text)

    def test_studio_236_cook_cannot_take_over_owner_recipe_through_edit_or_history(self):
        client = self.cook_client()
        attempts = [
            ("/api/recipes/edit", {"recipe_kind": "meal", "recipe_id": self.meal_id, "meal_id": self.meal_id,
                                   "title": "cook took it", "ingredients_text": "cook", "instructions_text": "cook"}),
            (f"/apps/recipes/meals/{self.meal_id}/history/1/restore", {}),
        ]
        for url, data in attempts:
            with self.subTest(url=url):
                answer = client.post(url, json=data, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)
                self.assert_owner_unchanged(url)

    # ------------------------------------------------------------------ connector tools

    def test_studio_236_cook_connector_tools_with_owner_ids(self):
        from core.connector.tools import ToolError
        from database import reset_current_user_id, set_current_user_id

        tools = self.connector.tools()
        user = {"id": self.cook, "email": self.cook_email}
        calls = [
            ("kitchen_list_shopping_lists", {}),
            ("kitchen_list_shopping_lists", {"finished": True}),
            ("kitchen_week_list", {}),
            ("kitchen_get_shopping_list", {"list_id": self.list_id}),
            ("kitchen_add_items", {"list_id": self.list_id, "items": ["cook extra"]}),
            ("kitchen_check_items", {"list_id": self.list_id, "keys": ["anything"]}),
            ("kitchen_remove_items", {"list_id": self.list_id, "keys": ["anything"]}),
            ("kitchen_finish_shopping_list", {"list_id": self.list_id}),
            ("kitchen_search_recipes", {"query": ""}),
            ("kitchen_search_recipes", {"query": "stew"}),
            ("kitchen_get_recipe", {"recipe_id": self.meal_id}),
            ("kitchen_save_cooking_note", {"recipe_id": self.meal_id, "note": "cook was here"}),
            ("kitchen_share_recipe", {"recipe_id": self.meal_id, "recipient_email": self.cook_email}),
            ("kitchen_revoke_recipe_share", {"recipe_id": self.meal_id, "recipient_email": self.cook_email}),
            ("kitchen_recipe_history", {"recipe_id": self.meal_id}),
            ("kitchen_propose_recipe_change", {"recipe_id": self.meal_id, "title": "cook took it",
                                               "reason": "probe"}),
        ]
        for name, args in calls:
            with self.subTest(tool=name, args=args):
                token = set_current_user_id(self.cook)
                try:
                    try:
                        answer = repr(tools.call(name, args, user))
                    except ToolError as exc:
                        answer = str(exc)
                finally:
                    reset_current_user_id(token)
                self.assert_no_leak(name, answer)
                self.assert_owner_unchanged(name)


if __name__ == "__main__":
    unittest.main()
