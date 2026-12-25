"""Tests for Trainer self-signup, COROS vs Strava AI access split, and shared Trainer AI metering."""

import io
import os
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.trainer import connector as trainer_connector, onboarding as trainer_onboarding, source_policy
from core import ai_usage
from core.invitations import Invitations
from core.trainer_signup import TrainerSignup
from database import Database, reset_current_user_id, set_current_user_id


class FakeDelivery:
    available = True

    def __init__(self):
        self.sent = []

    def send_verification(self, email, display_name, verify_url):
        self.sent.append((email, display_name, verify_url))


class FakeNotifications:
    def __init__(self):
        self.posts = []

    def post(self, *args, **kwargs):
        self.posts.append((args, kwargs))


class TrainerSignupAndAITiersTests(unittest.TestCase):
    def setUp(self):
        import api
        from apps.trainer import routes as trainer_routes

        self.api = api
        self.trainer_routes = trainer_routes
        self.old_db = api.db
        self.old_trainer_db = trainer_routes._state.get("db")
        self.env = patch.dict(os.environ, {
            ai_usage.GLOBAL_LIMIT_ENV: "100",
            ai_usage.BETA_BUDGET_ENV: "5",
            ai_usage.RESERVATION_ENV: "0.05",
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "OPENAI_API_KEY": "test-openai-key",
        })
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "trainer_signup.db"))
        self.db.init()
        api.db = self.db
        trainer_routes.configure(self.db)
        ai_usage.configure(self.db)

        self.owner = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.delivery = FakeDelivery()
        self.signup = TrainerSignup(self.db, self.delivery)
        self.now = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)

    def tearDown(self):
        ai_usage.configure(None)
        self.api.db = self.old_db
        self.trainer_routes.configure(self.old_trainer_db)
        self.env.stop()
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def _token(self):
        return self.delivery.sent[-1][2].rsplit("/", 1)[-1]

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

    def test_trainer_self_signup_auto_activates_logs_in_and_isolates_to_trainer(self):
        notices = FakeNotifications()
        client = TestClient(self.api.app, follow_redirects=False)
        with (patch.object(self.api, "trainer_signup_service", return_value=self.signup),
              patch.object(self.api.notify_routes, "store", return_value=notices)):
            res = client.post("/trainer/signup", data={
                "display_name": "Runner One",
                "email": "runner1@example.test",
                "password": "long-enough-password",
                "confirm_password": "long-enough-password",
            })
            self.assertEqual(200, res.status_code)
            self.assertIn("Check your email", res.text)
            verify_token = self._token()

            verified = client.get(f"/trainer/signup/verify/{verify_token}")
            self.assertEqual(303, verified.status_code)
            self.assertEqual("/apps/trainer/welcome", verified.headers["location"])
            self.assertIn(self.api.SESSION_COOKIE_NAME, verified.cookies)
            self.assertEqual(1, len(notices.posts))

            # Replay from anonymous client fails closed.
            replay = TestClient(self.api.app, follow_redirects=False).get(f"/trainer/signup/verify/{verify_token}")
            self.assertEqual(400, replay.status_code)

        user = dict(self.db.get_user_by_email("runner1@example.test"))
        self.assertEqual("active", user["status"])
        self.assertEqual({"trainer"}, Invitations(self.db).apps_for_user(user["id"]))

        # Cannot open Kitchen; can open Trainer welcome and see COROS vs Strava options.
        auth_client = self._client_for(user["id"])
        self.assertEqual(303, auth_client.get("/apps/recipes", follow_redirects=False).status_code)
        welcome = auth_client.get("/apps/trainer/welcome")
        self.assertEqual(200, welcome.status_code)
        self.assertIn("COROS — Direct watch sync + Ask Deeter AI", welcome.text)
        self.assertNotIn("Strava — Activity sync + full analytics (no AI)", welcome.text)
        with patch.dict(os.environ, {"TRAINER_STRAVA_SIGNUP_ENABLED": "1"}):
            welcome_with_strava = auth_client.get("/apps/trainer/welcome")
            self.assertIn("Strava — Activity sync + full analytics (no AI)", welcome_with_strava.text)

    def test_coros_gets_metered_ask_deeter_ai_while_strava_stays_analytics_only(self):
        # Create two Trainer members: one chooses COROS, one chooses Strava.
        coros_uid = self.db.create_user("coros@example.test", "Coros Runner", "x")
        strava_uid = self.db.create_user("strava@example.test", "Strava Runner", "x")
        invites = Invitations(self.db)
        for uid, email, name, provider in (
            (coros_uid, "coros@example.test", "Coros Runner", "coros"),
            (strava_uid, "strava@example.test", "Strava Runner", "strava"),
        ):
            made = invites.create("trainer", email, name, self.owner)
            accepted = invites.accept(made["token"], email, uid)
            onb = trainer_onboarding.Onboarding(self.db)
            onb.invited(uid, accepted["id"])
            onb.accept(uid, provider, True, True)

        # Policy checks
        self.assertTrue(source_policy.trainer_ai_access(self.db, coros_uid)["allowed"])
        self.assertTrue(trainer_connector.ai_allowed(coros_uid))
        self.assertFalse(source_policy.trainer_ai_access(self.db, strava_uid)["allowed"])
        self.assertFalse(trainer_connector.ai_allowed(strava_uid))

        # Both Trainer members are metered by core.ai_usage.
        self.assertTrue(ai_usage.status(coros_uid))
        self.assertTrue(ai_usage.status(strava_uid))

        # Dock UI: COROS sees Ask Deeter button; Strava hides it.
        coros_client = self._client_for(coros_uid)
        strava_client = self._client_for(strava_uid)
        self.assertIn('id="ask-open"', coros_client.get("/apps/trainer/welcome").text)
        self.assertNotIn('id="ask-open"', strava_client.get("/apps/trainer/welcome").text)
        self.assertIn("Connect Strava", strava_client.get("/apps/trainer/welcome").text)

        # Ask Deeter API: COROS routes to TRAINER_PILOT_CHAT (Trainer tools only); Strava is refused with zero LLM call.
        captured = {}

        def fake_answer(setup, text, history=(), page_url="", page_title="", **kwargs):
            captured["setup"] = setup
            return {"reply": "Your COROS threshold pace is ready once runs sync.", "do": []}

        with patch.object(self.api.dieter_chat, "answer", side_effect=fake_answer) as mock_answer:
            res_strava = strava_client.post(
                "/api/dieter/action",
                json={"content": "How was my run?", "page_url": "/apps/trainer", "page_title": "Trainer"},
            )
            self.assertEqual(200, res_strava.status_code)
            self.assertIn("Strava", res_strava.json()["assistant_message"])
            self.assertEqual("none", res_strava.json()["model"])
            mock_answer.assert_not_called()

            res_coros = coros_client.post(
                "/api/dieter/action",
                json={"content": "How was my run?", "page_url": "/apps/trainer", "page_title": "Trainer"},
            )
            self.assertEqual(200, res_coros.status_code)
            self.assertIn("COROS", res_coros.json()["assistant_message"])
            self.assertIs(captured["setup"], self.api.TRAINER_PILOT_CHAT)
            mock_answer.assert_called_once()

        # Voice transcription: Strava refused 403 without spending credits; COROS works and meters usage.
        res_voice_strava = strava_client.post(
            "/api/dieter/transcribe",
            files={"audio": ("clip.webm", io.BytesIO(b"abc"), "audio/webm")},
        )
        self.assertEqual(403, res_voice_strava.status_code)
        self.assertEqual(0, ai_usage.status(strava_uid)["daily"]["used"])

        fake_openai = SimpleNamespace(
            OpenAI=lambda **kw: SimpleNamespace(
                audio=SimpleNamespace(
                    transcriptions=SimpleNamespace(create=lambda **kw: SimpleNamespace(text="legs felt good"))
                )
            )
        )
        with patch.dict(sys.modules, {"openai": fake_openai}):
            res_voice_coros = coros_client.post(
                "/api/dieter/transcribe",
                files={"audio": ("clip.webm", io.BytesIO(b"abc"), "audio/webm")},
            )
        self.assertEqual(200, res_voice_coros.status_code)
        self.assertEqual("legs felt good", res_voice_coros.json()["text"])
        self.assertEqual(1, ai_usage.status(coros_uid)["daily"]["used"])

        # TRAINER_PILOT_CHAT exposes only trainer_ tools and zero personal memory.
        tool_names = [s["name"] for ts in self.api.TRAINER_PILOT_CHAT.toolsets for s in ts.list()]
        self.assertTrue(tool_names)
        for name in tool_names:
            self.assertTrue(name.startswith("trainer_"), f"Unexpected non-trainer tool: {name}")
        self.assertIsNone(self.api.TRAINER_PILOT_CHAT.memory)
        self.assertIsNone(self.api.TRAINER_PILOT_CHAT.log_for_later)


if __name__ == "__main__":
    unittest.main()
