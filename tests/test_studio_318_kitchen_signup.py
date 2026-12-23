import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.kitchen_signup import KitchenSignup, ResendDelivery, safe_return_path
from core.invitations import Invitations
from database import Database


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


class KitchenSelfSignupTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "test.db"))
        self.db.init()
        self.owner = self.db.create_user("owner@example.com", "Owner", "hash", "admin")
        self.delivery = FakeDelivery()
        self.signup = KitchenSignup(self.db, self.delivery)
        self.now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        self.recipe_path = "/recipes/shared/" + "a" * 32

    def request(self, email="new@example.com", client="client"):
        return self.signup.request(
            email, "New Cook", "password-hash", self.recipe_path,
            KitchenSignup.client_fingerprint(client), "https://askdieter.ai", now=self.now,
        )

    def token(self):
        return self.delivery.sent[-1][2].rsplit("/", 1)[-1]

    def test_verification_creates_only_pending_kitchen_access_until_approved(self):
        self.request()
        row = self.db.connect().execute("SELECT * FROM kitchen_signup_requests").fetchone()
        self.assertNotEqual(row["token_hash"], self.token())
        self.assertNotIn(self.token(), tuple(row))

        verified = self.signup.verify(self.token(), now=self.now + timedelta(minutes=1))
        user = dict(self.db.get_user_by_id(verified["user_id"]))
        self.assertEqual("pending", user["status"])
        self.assertEqual({"kitchen"}, self.signup.is_self_service_member(user["id"]) and
                         Invitations(self.db).apps_for_user(user["id"], active_only=False))
        self.assertEqual(set(), Invitations(self.db).apps_for_user(user["id"]))

        self.assertTrue(self.signup.set_approval(user["id"], True, self.now + timedelta(minutes=2)))
        self.db.update_user_status(user["id"], "active")
        self.assertEqual({"kitchen"}, Invitations(self.db).apps_for_user(user["id"]))
        with self.assertRaisesRegex(ValueError, "invalid or expired"):
            self.signup.verify(self.token(), now=self.now + timedelta(minutes=3))

    def test_duplicate_email_is_generic_and_creates_nothing(self):
        self.assertIsNone(self.signup.request(
            "OWNER@example.com", "Someone", "hash", self.recipe_path,
            KitchenSignup.client_fingerprint("other"), "https://askdieter.ai", now=self.now,
        ))
        self.assertEqual([], self.delivery.sent)
        count = self.db.connect().execute("SELECT COUNT(*) FROM kitchen_signup_requests").fetchone()[0]
        self.assertEqual(0, count)

    def test_duplicate_email_route_points_to_login_instead_of_claiming_email_was_sent(self):
        import api

        client = TestClient(api.app)
        with (patch.object(api, "db", self.db),
              patch.object(api, "kitchen_signup_service", return_value=self.signup)):
            response = client.post("/kitchen/signup", data={
                "email": "owner@example.com", "display_name": "Owner",
                "password": "long-enough-password", "confirm_password": "long-enough-password",
                "return_to": self.recipe_path,
            })
        self.assertIn("already exists", response.text)
        self.assertNotIn("Check your email", response.text)
        self.assertEqual([], self.delivery.sent)

    def test_rate_limits_email_and_client_and_rejects_unsafe_return(self):
        for index in range(4):
            self.signup.request(
                f"cook{index}@example.com", "Cook", "hash", "//evil.example/steal",
                KitchenSignup.client_fingerprint("same-client"), "https://askdieter.ai", now=self.now,
            )
        with self.assertRaisesRegex(ValueError, "Too many"):
            self.signup.request(
                "fifth@example.com", "Cook", "hash", self.recipe_path,
                KitchenSignup.client_fingerprint("same-client"), "https://askdieter.ai", now=self.now,
            )
        paths = [row[0] for row in self.db.connect().execute(
            "SELECT return_path FROM kitchen_signup_requests"
        ).fetchall()]
        self.assertEqual(["/apps/recipes"] * 4, paths)
        self.assertEqual("/apps/recipes", safe_return_path("/admin/members"))

    def test_global_daily_delivery_cap_fails_closed(self):
        with patch.dict("os.environ", {"KITCHEN_SIGNUP_DAILY_LIMIT": "2"}):
            self.request("one@example.com", "one")
            self.request("two@example.com", "two")
            with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
                self.request("three@example.com", "three")
        self.assertEqual(2, len(self.delivery.sent))

    def test_verification_initializes_membership_schema_before_transaction(self):
        self.request()
        states = []
        original = Invitations._conn

        def observed(service):
            states.append(service.db.connect().in_transaction)
            return original(service)

        with patch.object(Invitations, "_conn", observed):
            verified = self.signup.verify(self.token(), now=self.now + timedelta(minutes=1))
        self.assertEqual([False], states)
        self.assertIsNotNone(self.db.get_user_by_id(verified["user_id"]))
        self.assertTrue(self.db.connect().execute(
            "SELECT consumed_at FROM kitchen_signup_requests"
        ).fetchone()[0])

    def test_rotating_user_agent_cannot_bypass_same_ip_limit(self):
        import api

        client = TestClient(api.app)
        with (patch.object(api, "db", self.db),
              patch.object(api, "kitchen_signup_service", return_value=self.signup)):
            for index in range(4):
                response = client.post("/kitchen/signup", headers={
                    "x-forwarded-for": "203.0.113.7", "user-agent": f"rotated-{index}",
                }, data={"email": f"route{index}@example.com", "display_name": "Cook",
                         "password": "long-enough-password", "confirm_password": "long-enough-password",
                         "return_to": self.recipe_path})
                self.assertIn("Check your email", response.text)
            blocked = client.post("/kitchen/signup", headers={
                "x-forwarded-for": "203.0.113.7", "user-agent": "another-agent",
            }, data={"email": "blocked@example.com", "display_name": "Cook",
                     "password": "long-enough-password", "confirm_password": "long-enough-password",
                     "return_to": self.recipe_path})
        self.assertIn("Too many signup attempts", blocked.text)

    def test_unavailable_delivery_fails_closed_without_account(self):
        delivery = FakeDelivery()
        delivery.available = False
        with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
            KitchenSignup(self.db, delivery).request(
                "new@example.com", "New", "hash", self.recipe_path,
                KitchenSignup.client_fingerprint("client"), "https://askdieter.ai", now=self.now,
            )
        self.assertIsNone(self.db.get_user_by_email("new@example.com"))

    def test_provider_failure_records_only_redacted_status(self):
        class RejectedDelivery(FakeDelivery):
            def send_verification(self, email, display_name, verify_url):
                raise urllib.error.HTTPError(
                    verify_url, 403, "private provider response", {}, None
                )

        output = StringIO()
        with redirect_stdout(output), self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
            KitchenSignup(self.db, RejectedDelivery()).request(
                "new@example.com", "New", "hash", self.recipe_path,
                KitchenSignup.client_fingerprint("client"), "https://askdieter.ai", now=self.now,
            )
        row = self.db.connect().execute(
            "SELECT delivery_error FROM kitchen_signup_requests"
        ).fetchone()
        self.assertEqual("resend_http_403", row["delivery_error"])
        self.assertEqual("Kitchen signup delivery failed: resend_http_403\n", output.getvalue())
        self.assertNotIn("private provider response", output.getvalue())

    @patch("core.kitchen_signup.urllib.request.urlopen")
    def test_resend_request_identifies_kitchen_instead_of_python_urllib(self, urlopen):
        response = urlopen.return_value.__enter__.return_value
        response.status = 200

        ResendDelivery("test-key", "kitchen@example.com").send_verification(
            "cook@example.com", "Cook", "https://askdieter.ai/kitchen/signup/verify/token"
        )

        request = urlopen.call_args.args[0]
        self.assertEqual("Deeter-Kitchen/1.0 (+https://askdieter.ai)", request.get_header("User-agent"))
        self.assertNotIn("Python-urllib", request.get_header("User-agent"))

    def test_public_routes_send_one_admin_approval_notice_and_replay_none(self):
        import api

        notices = FakeNotifications()
        client = TestClient(api.app, follow_redirects=False)
        with (patch.object(api, "db", self.db),
              patch.object(api, "kitchen_signup_service", return_value=self.signup),
              patch.object(api.notify_routes, "store", return_value=notices)):
            response = client.post("/kitchen/signup", data={
                "email": "route@example.com", "display_name": "Route Cook",
                "password": "long-enough-password", "confirm_password": "long-enough-password",
                "return_to": self.recipe_path,
            })
            self.assertEqual(200, response.status_code)
            self.assertIn("Check your email", response.text)
            token = self.token()
            verified = client.get(f"/kitchen/signup/verify/{token}")
            self.assertEqual(200, verified.status_code)
            self.assertIn("waiting for owner approval", verified.text)
            self.assertEqual(1, len(notices.posts))
            args, kwargs = notices.posts[0]
            self.assertEqual(self.owner, args[0])
            self.assertEqual("kitchen", args[1])
            self.assertTrue(args[2].startswith("kitchen-signup:"))
            self.assertEqual("review", kwargs["kind"])
            self.assertTrue(kwargs["push"])
            replay = client.get(f"/kitchen/signup/verify/{token}")
            self.assertEqual(400, replay.status_code)
            self.assertEqual(1, len(notices.posts))

    def test_general_registration_notifies_admin_and_recipe_login_uses_kitchen_signup(self):
        import api

        notices = FakeNotifications()
        client = TestClient(api.app, follow_redirects=False)
        with (patch.object(api, "db", self.db),
              patch.object(api.notify_routes, "store", return_value=notices)):
            login = client.get("/login", params={"next": self.recipe_path})
            with patch.object(api, "SIGNUPS_OPEN", True):
                registered = client.post("/register", data={
                    "email": "pending@example.com", "display_name": "Pending Cook",
                    "password": "long-enough-password", "trainer_mode_request": "athlete",
                })

        self.assertIn(f'href="/kitchen/signup?return_to={self.recipe_path}"', login.text)
        self.assertNotIn('href="/register">Create an account', login.text)
        self.assertEqual(303, registered.status_code)
        self.assertEqual("/registration-pending", registered.headers["location"])
        self.assertEqual(1, len(notices.posts))
        args, kwargs = notices.posts[0]
        self.assertEqual(self.owner, args[0])
        self.assertTrue(args[2].startswith("registration:"))
        self.assertEqual("review", kwargs["kind"])
        self.assertTrue(kwargs["push"])


if __name__ == "__main__":
    unittest.main()
