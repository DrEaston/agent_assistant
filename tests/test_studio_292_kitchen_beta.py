import os
import json
import secrets
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from apps.kitchen import onboarding
from core import ai_usage
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class Studio292KitchenQuotaTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {ai_usage.GLOBAL_LIMIT_ENV: "1000"})
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.invitee = self.db.create_user("invitee@example.test", "Invitee", "x")
        self.outsider = self.db.create_user("outsider@example.test", "Outsider", "x")
        invite = Invitations(self.db).create("kitchen", "invitee@example.test", "Invitee", self.owner)
        Invitations(self.db).accept(invite["token"], "invitee@example.test", self.invitee)
        ai_usage.configure(self.db)

    def tearDown(self):
        ai_usage.configure(None)
        self.env.stop()
        if self.db.conn:
            self.db.conn.close()
            self.db.conn = None
        self.tmp.cleanup()

    def _as(self, user_id, callback):
        token = set_current_user_id(user_id)
        try:
            return callback()
        finally:
            reset_current_user_id(token)

    def test_default_custom_boundary_reset_and_kitchen_membership(self):
        self._as(self.invitee, ai_usage.check)
        summary = ai_usage.admin_summary()[self.invitee]
        self.assertEqual(ai_usage.DEFAULT_DAILY_LIMIT, summary["daily_limit"])

        ai_usage.set_limit(self.invitee, 1)
        with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "tomorrow"):
            self._as(self.invitee, ai_usage.check)
        with patch.object(ai_usage, "_today", return_value="2099-01-02"):
            self._as(self.invitee, ai_usage.check)

        self._as(self.owner, ai_usage.check)
        self._as(self.outsider, ai_usage.check)
        rows = self.db.connect().execute(
            "SELECT user_id, calls FROM ai_daily_usage ORDER BY user_id"
        ).fetchall()
        self.assertEqual([(self.invitee, 1), (self.invitee, 1)], [(r[0], r[1]) for r in rows])

    def test_concurrent_requests_reserve_only_the_last_available_call(self):
        ai_usage.set_limit(self.invitee, 1)
        barrier = threading.Barrier(3)
        outcomes = []

        def attempt():
            token = set_current_user_id(self.invitee)
            try:
                barrier.wait()
                ai_usage.check()
                outcomes.append("admitted")
            except ai_usage.DailyAILimitReached:
                outcomes.append("denied")
            finally:
                reset_current_user_id(token)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        self.assertCountEqual(outcomes, ["admitted", "denied"])
        usage = self.db.connect().execute(
            "SELECT calls FROM ai_daily_usage WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        denial = self.db.connect().execute(
            "SELECT reason FROM ai_daily_denials WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        self.assertEqual(1, usage)
        self.assertEqual("user_limit", denial)

    def test_recipe_scan_returns_friendly_cap_without_calling_provider(self):
        import api

        ai_usage.configure(self.db)
        ai_usage.set_limit(self.invitee, 0)
        downstream_provider = Mock()
        service = Mock()

        def scan(_group):
            ai_usage.check()
            return downstream_provider()

        service.extract_group.side_effect = scan
        group = {"id": 77}
        with patch.object(api, "db", self.db), patch.object(api, "recipe_ocr_service", service):
            result = self._as(self.invitee, lambda: api.run_recipe_group_extraction(group))

        # The route-level helper translates the shared exception into the same
        # friendly response used by Ask Dieter, and no provider work follows it.
        self.assertEqual("error", result["status"])
        self.assertIn("tomorrow", result["error"])
        downstream_provider.assert_not_called()
        denial = self.db.connect().execute(
            "SELECT reason FROM ai_daily_denials WHERE user_id=?", (self.invitee,)
        ).fetchone()[0]
        self.assertEqual("user_limit", denial)


class Studio292KitchenOnboardingTests(unittest.TestCase):
    def setUp(self):
        import api
        from apps.kitchen.shopping import router as shopping

        self.api = api
        self.shopping = shopping
        self.old_db = api.db
        self.old_shopping = dict(shopping._state)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "onboarding.db"))
        self.db.init()
        api.db = self.db
        shopping.configure(
            self.db,
            meal_sources=api.shopping_meal_sources,
            pending_meals=api.shopping_pending_meals,
            component_sources=api.shopping_component_sources,
        )
        shopping._state["thanksgiving"] = lambda: (None, [])
        self.owner = self.db.create_user("beta-owner@example.test", "Owner", "x", role="admin")
        self.invitee = self.db.create_user("beta-cook@example.test", "Beta Cook", "x")
        invite = Invitations(self.db).create(
            "kitchen", "beta-cook@example.test", "Beta Cook", self.owner
        )
        Invitations(self.db).accept(invite["token"], "beta-cook@example.test", self.invitee)
        owner_token = set_current_user_id(self.owner)
        try:
            self.owner_recipe = self.db.create_saved_recipe_meal(
                "Owner-only saffron stew", "private ingredient", "private method", visibility="private"
            )
        finally:
            reset_current_user_id(owner_token)

        session_token = secrets.token_urlsafe(16)
        self.db.create_session(
            self.invitee,
            api.hash_session_token(session_token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        self.client = TestClient(api.app)
        self.client.cookies.set(api.SESSION_COOKIE_NAME, session_token)

    def tearDown(self):
        self.api.db = self.old_db
        self.shopping._state.update(self.old_shopping)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_invitee_accepts_consent_and_lands_in_shared_empty_cookbook(self):
        before_consent = self.client.get("/apps/recipes", follow_redirects=False)
        self.assertEqual(303, before_consent.status_code)
        self.assertEqual("/apps/recipes/welcome", before_consent.headers["location"])

        accepted = self.client.post(
            "/apps/recipes/welcome/consent",
            data={"privacy": "yes", "terms": "yes"},
            follow_redirects=False,
        )
        self.assertEqual(303, accepted.status_code)
        self.assertEqual("/apps/recipes", accepted.headers["location"])
        self.assertTrue(onboarding.Consent(self.db).accepted_current(self.invitee))

        for path in ("/apps/recipes", "/apps/recipes/library"):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(200, page.status_code)
                self.assertIn("Start your cookbook", page.text)
                self.assertIn('href="/apps/recipes/create-meal"', page.text)
                self.assertIn('href="/apps/recipes/import"', page.text)
                self.assertNotIn("Owner-only saffron stew", page.text)
                for escaped_app in ("/apps/assistant", "/apps/trainer", "/apps/issues"):
                    self.assertNotIn(f'href="{escaped_app}"', page.text)

    def test_invitee_direct_recipe_id_does_not_reveal_owner_recipe(self):
        onboarding.Consent(self.db).accept(self.invitee, True, True)
        answer = self.client.get(
            f"/apps/recipes/meals/{self.owner_recipe}", follow_redirects=True
        )
        self.assertLess(answer.status_code, 500)
        self.assertNotIn("Owner-only saffron stew", answer.text)
        self.assertNotIn("private ingredient", answer.text)

    def test_privacy_disclosure_is_linked_and_current_consent_is_enforced(self):
        welcome = self.client.get("/apps/recipes/welcome")
        self.assertEqual(200, welcome.status_code)
        self.assertIn('href="/kitchen/privacy"', welcome.text)
        self.assertIn('href="/kitchen/terms"', welcome.text)
        self.assertIn("25 requests each Phoenix day and 250 each month", welcome.text)
        self.assertIn("Kitchen approval and AI access are separate", welcome.text)

        declined = self.client.post(
            "/apps/recipes/welcome/consent", data={"privacy": "yes"}
        )
        self.assertEqual(200, declined.status_code)
        self.assertIn("Accept both the privacy notice and beta terms", declined.text)
        self.assertFalse(onboarding.Consent(self.db).accepted_current(self.invitee))

        accepted = self.client.post(
            "/apps/recipes/welcome/consent",
            data={"privacy": "yes", "terms": "yes"},
            follow_redirects=False,
        )
        self.assertEqual("/apps/recipes", accepted.headers["location"])
        record = onboarding.Consent(self.db).get(self.invitee)
        self.assertEqual(onboarding.PRIVACY_VERSION, record["privacy_version"])
        self.assertEqual(onboarding.TERMS_VERSION, record["terms_version"])

        help_page = self.client.get("/apps/recipes/help")
        self.assertEqual(200, help_page.status_code)
        self.assertIn('href="/kitchen/privacy"', help_page.text)
        self.assertIn('href="/kitchen/terms"', help_page.text)
        self.assertNotIn('href="/apps/assistant', help_page.text)

        privacy = self.client.get("/kitchen/privacy")
        self.assertIn("AI usage", privacy.text)
        self.assertIn("Get a copy", privacy.text)
        self.assertIn("Request removal", privacy.text)
        terms = self.client.get("/kitchen/terms")
        self.assertIn("25 requests per Phoenix day and 250 per month", terms.text)
        self.assertIn("Manual Kitchen tools remain available", terms.text)

        self.db.connect().execute(
            "UPDATE kitchen_tester_consent SET privacy_version='old' WHERE user_id=?",
            (self.invitee,),
        )
        self.db._commit()
        stale = self.client.get("/apps/recipes", follow_redirects=False)
        self.assertEqual(303, stale.status_code)
        self.assertEqual("/apps/recipes/welcome", stale.headers["location"])

    def test_export_is_scoped_and_labels_shared_recipe_provenance(self):
        onboarding.Consent(self.db).accept(self.invitee, True, True)
        invitee_token = set_current_user_id(self.invitee)
        try:
            own_id = self.db.create_saved_recipe_meal(
                "Invitee soup", "beans", "simmer", visibility="private"
            )
            self.db.add_recipe_meal_plan_item("meal", "Invitee soup", own_id)
            self.db.create_recipe_grocery_list("Invitee groceries", [], [{"name": "beans"}])
        finally:
            reset_current_user_id(invitee_token)
        owner_token = set_current_user_id(self.owner)
        try:
            shared_id = self.db.create_saved_recipe_meal(
                "Shared owner bread", "flour", "bake", visibility="private"
            )
            self.db.share_recipe("meal", shared_id, self.invitee)
        finally:
            reset_current_user_id(owner_token)

        response = self.client.get("/apps/recipes/data/export")
        self.assertEqual(200, response.status_code)
        self.assertIn("attachment", response.headers["content-disposition"])
        exported = json.loads(response.text)
        self.assertEqual("dieter.kitchen.export", exported["schema"])
        recipes = {row["title"]: row for row in exported["recipes"]}
        self.assertEqual("owned", recipes["Invitee soup"]["provenance"])
        self.assertEqual("shared_with_you", recipes["Shared owner bread"]["provenance"])
        self.assertNotIn("Owner-only saffron stew", recipes)
        self.assertEqual(["Invitee soup"], [row["title"] for row in exported["meal_plan"]])
        self.assertEqual(["Invitee groceries"], [row["title"] for row in exported["grocery_lists"]])

    def test_removal_request_requires_confirmation_is_csrf_safe_and_idempotent(self):
        onboarding.Consent(self.db).accept(self.invitee, True, True)
        page = self.client.get("/apps/recipes/data")
        self.assertIn("Download Kitchen data", page.text)
        self.assertIn("does not delete anything immediately", page.text)

        missing = self.client.post("/apps/recipes/data/removal-request")
        self.assertEqual(200, missing.status_code)
        self.assertIn("Confirm that you understand", missing.text)
        cross_site = self.client.post(
            "/apps/recipes/data/removal-request",
            data={"confirm": "remove-my-kitchen-data"},
            headers={"Origin": "https://not-kitchen.example"},
        )
        self.assertEqual(403, cross_site.status_code)

        for _ in range(2):
            accepted = self.client.post(
                "/apps/recipes/data/removal-request",
                data={"confirm": "remove-my-kitchen-data"},
                follow_redirects=False,
            )
            self.assertEqual(303, accepted.status_code)
        rows = self.db.connect().execute(
            "SELECT state FROM kitchen_removal_requests WHERE user_id=?", (self.invitee,)
        ).fetchall()
        self.assertEqual(["pending"], [row["state"] for row in rows])
        self.assertIsNotNone(self.db.get_recipe_complete_meal(self.owner_recipe))

    def test_data_routes_require_authentication(self):
        anonymous = TestClient(self.api.app)
        for path in ("/apps/recipes/data", "/apps/recipes/data/export"):
            response = anonymous.get(path, follow_redirects=False)
            self.assertEqual(303, response.status_code)
            self.assertTrue(response.headers["location"].startswith("/login"))

    def test_complete_synthetic_beta_journey(self):
        membership = Invitations(self.db).list()["memberships"]
        self.assertEqual(
            ["kitchen"],
            [row["app"] for row in membership if row["user_id"] == self.invitee],
        )

        accepted = self.client.post(
            "/apps/recipes/welcome/consent",
            data={"privacy": "yes", "terms": "yes"},
            follow_redirects=False,
        )
        self.assertEqual("/apps/recipes", accepted.headers["location"])
        empty = self.client.get("/apps/recipes")
        self.assertIn("Start your cookbook", empty.text)
        self.assertNotIn("Owner-only saffron stew", empty.text)
        self.assertNotIn('href="/apps/assistant', empty.text)

        user_token = set_current_user_id(self.invitee)
        try:
            self.db.create_saved_recipe_meal(
                "Synthetic first soup", "lentils", "simmer", visibility="private"
            )
        finally:
            reset_current_user_id(user_token)
        cookbook = self.client.get("/apps/recipes/library")
        self.assertIn("Synthetic first soup", cookbook.text)
        self.assertNotIn("Owner-only saffron stew", cookbook.text)

        with patch.dict(os.environ, {ai_usage.GLOBAL_LIMIT_ENV: "1000"}):
            ai_usage.configure(self.db)
            ai_usage.set_limit(self.invitee, 1)
            user_token = set_current_user_id(self.invitee)
            try:
                ai_usage.check()
                with self.assertRaisesRegex(ai_usage.DailyAILimitReached, "tomorrow"):
                    ai_usage.check()
            finally:
                reset_current_user_id(user_token)
                ai_usage.configure(None)

        exported = self.client.get("/apps/recipes/data/export")
        self.assertEqual(200, exported.status_code)
        recipe_titles = [row["title"] for row in exported.json()["recipes"]]
        self.assertEqual(["Synthetic first soup"], recipe_titles)

        requested = self.client.post(
            "/apps/recipes/data/removal-request",
            data={"confirm": "remove-my-kitchen-data"},
            follow_redirects=False,
        )
        self.assertEqual(303, requested.status_code)
        pending = self.db.connect().execute(
            "SELECT state FROM kitchen_removal_requests WHERE user_id=?", (self.invitee,)
        ).fetchone()
        self.assertEqual("pending", pending["state"])
        self.assertIsNotNone(self.db.get_recipe_complete_meal(self.owner_recipe))


if __name__ == "__main__":
    unittest.main()
