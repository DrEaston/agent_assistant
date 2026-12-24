import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.password_reset import PasswordReset
from database import Database


class FakeDelivery:
    available = True

    def __init__(self):
        self.sent = []

    def send_password_reset(self, email, reset_url):
        self.sent.append((email, reset_url))


class PasswordResetTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "test.db"))
        self.db.init()
        self.user_id = self.db.create_user("cook@example.com", "Cook", "old-hash", "user")
        self.delivery = FakeDelivery()
        self.resets = PasswordReset(self.db, self.delivery)
        self.now = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)

    def request(self, email="cook@example.com", client="client"):
        return self.resets.request(
            email, PasswordResetFingerprint(client), "https://askdieter.ai", now=self.now
        )

    def token(self):
        return self.delivery.sent[-1][1].rsplit("/", 1)[-1]

    def test_link_is_single_use_time_limited_and_clears_sessions(self):
        self.db.create_session(self.user_id, "session-hash", "2099-01-01T00:00:00")
        self.request()
        token = self.token()
        self.assertNotEqual(token, self.db.connect().execute(
            "SELECT token_hash FROM password_reset_requests"
        ).fetchone()[0])

        self.resets.reset(token, "new-hash", now=self.now + timedelta(minutes=1))

        self.assertEqual("new-hash", self.db.get_user_by_id(self.user_id)["password_hash"])
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM user_sessions").fetchone()[0])
        with self.assertRaisesRegex(ValueError, "invalid or expired"):
            self.resets.reset(token, "another-hash", now=self.now + timedelta(minutes=2))

    def test_unknown_email_gets_no_message_but_same_recorded_attempt(self):
        self.request("missing@example.com")
        self.assertEqual([], self.delivery.sent)
        row = self.db.connect().execute("SELECT * FROM password_reset_requests").fetchone()
        self.assertEqual("missing@example.com", row["normalized_email"])
        self.assertIsNone(row["user_id"])

    def test_reset_rate_limit_matches_signup_limit(self):
        for index in range(4):
            self.request(client="same-client")
        with self.assertRaisesRegex(ValueError, "Too many"):
            self.request(client="same-client")


def PasswordResetFingerprint(value):
    from core.kitchen_signup import KitchenSignup
    return KitchenSignup.client_fingerprint(value)


class KitchenAuthPageTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "test.db"))
        self.db.init()
        self.db.create_user("owner@example.com", "Owner", "old-hash", "admin")

    def test_signup_rejects_mismatched_passwords_on_server(self):
        import api

        client = TestClient(api.app)
        with patch.object(api, "db", self.db):
            response = client.post("/kitchen/signup", data={
                "email": "new@example.com", "display_name": "New Cook",
                "password": "long-enough-password", "confirm_password": "different-password",
            })
        self.assertEqual(200, response.status_code)
        self.assertIn("Passwords do not match", response.text)
        self.assertIsNone(self.db.get_user_by_email("new@example.com"))

    def test_login_recipe_and_members_pages_offer_reset_actions(self):
        import api

        with patch.object(api, "db", self.db):
            login = TestClient(api.app).get("/login")
        self.assertIn('href="/forgot-password"', login.text)
        signup = Path("templates/kitchen_signup.html").read_text(encoding="utf-8")
        self.assertIn('name="confirm_password"', signup)
        self.assertIn("Passwords do not match.", signup)
        recipe = (Path("apps/kitchen/templates/public_recipe.html").read_text(encoding="utf-8"))
        self.assertIn("Sign up", recipe)
        self.assertIn("Log in", recipe)
        self.assertIn("Forgot password?", recipe)
        members = Path("templates/admin_members.html").read_text(encoding="utf-8")
        self.assertIn("Send reset link", members)

    def test_password_reset_email_uses_deeter_even_from_legacy_host(self):
        import api

        service = unittest.mock.Mock()
        with patch.object(api, "db", self.db), patch.object(
            api, "password_reset_service", return_value=service
        ):
            response = TestClient(api.app).post(
                "/forgot-password",
                data={"email": "owner@example.com"},
                headers={"host": "askdieter.ai"},
            )
        self.assertEqual(200, response.status_code)
        self.assertEqual("https://deeter.ai", service.request.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
