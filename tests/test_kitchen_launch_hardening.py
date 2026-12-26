"""Tests for Kitchen launch hardening: AI cost pricing, Kitchen-scoped Ask Deeter,
bake/import image access, and upload limits."""

import io
import os
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.kitchen.onboarding import Consent
from core import ai_usage
from core.invitations import Invitations
from database import Database, reset_current_user_id, set_current_user_id


class KitchenLaunchHardeningTests(unittest.TestCase):
    def setUp(self):
        import api

        self.api = api
        self.old_db = api.db
        self.old_uploads = api.recipe_uploads_dir
        self.old_cloud = api.cloud_persistence
        self.env = patch.dict(os.environ, {
            ai_usage.GLOBAL_LIMIT_ENV: "100",
            ai_usage.BETA_BUDGET_ENV: "5",
            ai_usage.RESERVATION_ENV: "0.05",
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "OPENAI_API_KEY": "test-openai-key",
        })
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "kitchen_hardening.db"))
        self.db.init()
        api.db = self.db
        ai_usage.configure(self.db)
        uploads_root = Path(self.tmp.name) / "uploads"
        api.recipe_uploads_dir = uploads_root / "recipe_images"
        api.recipe_uploads_dir.mkdir(parents=True, exist_ok=True)
        api.cloud_persistence = SimpleNamespace(
            enabled=False,
            ensure_upload_local=lambda rel: uploads_root / rel,
            sync_upload_file=lambda p: None,
        )

        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.cook = self.db.create_user("cook@example.test", "Cook", "x")
        self.other = self.db.create_user("other@example.test", "Other", "x")
        invites = Invitations(self.db)
        for uid, email, name in ((self.cook, "cook@example.test", "Cook"),
                                 (self.other, "other@example.test", "Other")):
            made = invites.create("kitchen", email, name, self.owner)
            invites.accept(made["token"], email, uid)
            Consent(self.db).accept(uid, True, True)

    def tearDown(self):
        ai_usage.configure(None)
        self.api.db = self.old_db
        self.api.recipe_uploads_dir = self.old_uploads
        self.api.cloud_persistence = self.old_cloud
        self.env.stop()
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _client_for(self, user_id):
        client = TestClient(self.api.app, raise_server_exceptions=False)
        token = secrets.token_urlsafe(16)
        self.db.create_session(
            user_id,
            self.api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_gpt_5_4_mini_and_gpt_5_4_settle_actual_cost_not_reservation(self):
        token = set_current_user_id(self.cook)
        try:
            ai_usage.check("ocr-mini-1", feature_key="kitchen_ocr")
            ai_usage.record("openai", "gpt-5.4-mini", 2000, 500)
            ai_usage.check("ocr-full-1", feature_key="kitchen_ocr")
            ai_usage.record("openai", "gpt-5.4", 2000, 500)
        finally:
            reset_current_user_id(token)
        rows = self.db.connect().execute(
            "SELECT request_key, reserved_microdollars, settled_microdollars "
            "FROM ai_usage_reservations ORDER BY id"
        ).fetchall()
        by_key = {row[0]: (row[1], row[2]) for row in rows}
        # 2000 * 0.75 + 500 * 4.50 = 3750 microdollars ($0.00375), far below $0.05 reservation override.
        self.assertEqual((50000, 3750), by_key["ocr-mini-1"])
        # 2000 * 2.50 + 500 * 15.00 = 12500 microdollars ($0.0125).
        self.assertEqual((50000, 12500), by_key["ocr-full-1"])

    def test_kitchen_pilot_chat_setup_is_strictly_kitchen_only(self):
        setup = self.api.KITCHEN_PILOT_CHAT
        self.assertIsNone(setup.memory)
        self.assertIsNone(setup.log_for_later)
        tool_names = [s["name"] for ts in setup.toolsets for s in ts.list() if setup.offer(s)]
        self.assertTrue(tool_names)
        for name in tool_names:
            self.assertTrue(name.startswith("kitchen_"), f"Unexpected non-kitchen tool: {name}")
            self.assertNotIn("thanksgiving", name)

    def test_kitchen_pilot_can_use_ask_deeter_without_touching_owner_chat_or_memory(self):
        client = self._client_for(self.cook)
        captured = {}

        def fake_answer(setup, text, history=(), page_url="", page_title="", **kwargs):
            captured["setup"] = setup
            captured["text"] = text
            captured["kwargs"] = kwargs
            return {"reply": "You have 0 recipes so far.", "do": []}

        with patch.object(self.api.dieter_chat, "answer", side_effect=fake_answer), \
                patch.object(self.api.memory_learn, "maybe_start") as mock_learn:
            res = client.post(
                "/api/dieter/action",
                json={
                    "content": "What recipes do I have?",
                    "page_url": "/apps/recipes",
                    "page_title": "Kitchen",
                },
            )
        self.assertEqual(200, res.status_code, res.text)
        self.assertEqual("You have 0 recipes so far.", res.json()["assistant_message"])
        self.assertIs(captured["setup"], self.api.KITCHEN_PILOT_CHAT)
        self.assertEqual(3, captured["kwargs"].get("max_rounds"))
        self.assertEqual(1500, captured["kwargs"].get("max_tokens"))
        mock_learn.assert_not_called()

    def test_kitchen_pilot_dock_shows_ask_button_and_hides_open_conversation(self):
        client = self._client_for(self.cook)
        res = client.get("/apps/recipes")
        self.assertEqual(200, res.status_code)
        self.assertIn('id="ask-open"', res.text)
        self.assertIn('id="ask-mic"', res.text)
        self.assertNotIn('id="ask-to-chat"', res.text)
        self.assertIn("const pilotOnly = true;", res.text)
        self.assertIn('class="dock-brand" href="/apps/recipes"', res.text)

    def test_kitchen_pilot_transcribe_enforces_size_and_quota(self):
        client = self._client_for(self.cook)
        # Oversized audio returns 413 without spending a credit.
        big = io.BytesIO(b"x" * (self.api.MAX_TRANSCRIBE_BYTES + 10))
        res_big = client.post("/api/dieter/transcribe", files={"audio": ("clip.webm", big, "audio/webm")})
        self.assertEqual(413, res_big.status_code)
        self.assertEqual(0, ai_usage.status(self.cook)["daily"]["used"])

        # Quota reached returns 429 cleanly instead of 500.
        ai_usage.set_limit(self.cook, 0, monthly_limit=50, enabled=True)
        res_limit = client.post(
            "/api/dieter/transcribe",
            files={"audio": ("clip.webm", io.BytesIO(b"abc"), "audio/webm")},
        )
        self.assertEqual(429, res_limit.status_code)

        # Within quota succeeds with mocked OpenAI transcription.
        ai_usage.set_limit(self.cook, 5, monthly_limit=50, enabled=True)
        fake_openai = SimpleNamespace(
            OpenAI=lambda **kw: SimpleNamespace(
                audio=SimpleNamespace(
                    transcriptions=SimpleNamespace(create=lambda **kw: SimpleNamespace(text="add milk"))
                )
            )
        )
        with patch.dict(sys.modules, {"openai": fake_openai}):
            res_ok = client.post(
                "/api/dieter/transcribe",
                files={"audio": ("clip.webm", io.BytesIO(b"abc"), "audio/webm")},
            )
        self.assertEqual(200, res_ok.status_code, res_ok.text)
        self.assertEqual("add milk", res_ok.json()["text"])

    def test_kitchen_pilot_import_image_access_is_owner_scoped_and_bakes_allowed(self):
        project = self.db.add_project("Recipes", "Kitchen")
        action_id = self.db.add_recommended_action(project, "Import")
        test_file = self.api.recipe_uploads_dir / "sample.jpg"
        test_file.write_bytes(b"\xff\xd8\xff\xd9")

        token = set_current_user_id(self.cook)
        try:
            group_id = self.db.create_recipe_image_group(project, action_id, "Cook card")
            self.db.add_recipe_image(project, action_id, "recipe_images/sample.jpg", "sample.jpg",
                                     "image/jpeg", group_id, "front")
        finally:
            reset_current_user_id(token)

        image_id = self.db.connect().execute("SELECT id FROM recipe_images LIMIT 1").fetchone()[0]
        cook_client = self._client_for(self.cook)
        other_client = self._client_for(self.other)

        self.assertEqual(200, cook_client.get(f"/apps/recipes/import/images/{image_id}").status_code)
        self.assertEqual(404, other_client.get(f"/apps/recipes/import/images/{image_id}").status_code)
        # /kitchen/bakes/<id>/image reaches the bake handler (404 missing post, not 303 pilot redirect).
        bake_res = cook_client.get("/kitchen/bakes/nonexistent/image", follow_redirects=False)
        self.assertEqual(404, bake_res.status_code)

    def test_recipe_upload_enforces_size_and_daily_cap_for_non_admins(self):
        project = self.db.add_project("Recipes", "Kitchen")
        action_id = self.db.add_recommended_action(project, "Import")
        cook_client = self._client_for(self.cook)

        oversized = io.BytesIO(b"%PDF-1.4\n" + b"0" * (self.api.MAX_RECIPE_UPLOAD_BYTES + 10))
        res = cook_client.post(
            "/apps/recipes/import/upload",
            data={"project_id": str(project), "action_id": str(action_id), "import_mode": "single"},
            files=[("files", ("huge.pdf", oversized, "application/pdf"))],
            follow_redirects=False,
        )
        self.assertEqual(303, res.status_code)
        self.assertIn("larger+than+12+MB", res.headers["location"])
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM recipe_images").fetchone()[0])

        # Seed MAX_DAILY_RECIPE_UPLOADS rows for cook and verify next upload is rejected.
        token = set_current_user_id(self.cook)
        try:
            group_id = self.db.create_recipe_image_group(project, action_id, "Existing")
            for idx in range(self.api.MAX_DAILY_RECIPE_UPLOADS):
                self.db.add_recipe_image(project, action_id, f"recipe_images/f{idx}.pdf", f"f{idx}.pdf",
                                         "application/pdf", group_id, "pdf")
        finally:
            reset_current_user_id(token)

        small = io.BytesIO(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF")
        res_cap = cook_client.post(
            "/apps/recipes/import/upload",
            data={"project_id": str(project), "action_id": str(action_id), "import_mode": "single"},
            files=[("files", ("extra.pdf", small, "application/pdf"))],
            follow_redirects=False,
        )
        self.assertEqual(303, res_cap.status_code)
        self.assertIn("Daily+upload+limit", res_cap.headers["location"])


if __name__ == "__main__":
    unittest.main()
