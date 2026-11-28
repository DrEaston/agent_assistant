"""Runner accounts (apps/trainer/invites.py, api.py): a friend opens an invite link, makes an account and lands in
Trainer's welcome page; the account opens Trainer and nothing else of the household's Dieter."""

import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta

from fastapi.testclient import TestClient


class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        from apps.trainer import invites
        cls.api, cls.db, cls.invites = api, api.db, invites
        cls.admin = cls.db.create_user(f"admin-{uuid.uuid4().hex[:6]}@example.com", "Admin",
                                       api.hash_password("admin-password"), "admin")

    def signed_in(self, user_id):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(user_id, self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def join(self, token, email=None, password="long-enough"):
        email = email or f"friend-{uuid.uuid4().hex[:6]}@example.com"
        client = TestClient(self.api.app)
        response = client.post(f"/join/{token}", data={"name": "Sam", "email": email, "password": password},
                               follow_redirects=False)
        return client, response, email

    def test_an_invite_makes_a_runner_who_lands_on_welcome(self):
        token = self.invites.Invites(self.db).create(self.admin, "Sam")
        page = TestClient(self.api.app).get(f"/join/{token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'action="/join/{token}"', page.text)
        client, response, email = self.join(token)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/apps/trainer/welcome")
        self.assertEqual(self.db.get_user_by_email(email)["role"], "runner")
        welcome = client.get("/apps/trainer/welcome")
        self.assertEqual(welcome.status_code, 200)
        self.assertIn("Connect COROS", welcome.text)
        self.assertIn("Log out", welcome.text)          # the runner bar, not the household dock
        self.assertNotIn("/apps/recipes", welcome.text)
        again = self.join(token)[1]                       # the link works once
        self.assertEqual(again.status_code, 200)
        self.assertIn("Ask for a new one", again.text)

    def test_a_runner_only_opens_trainer(self):
        token = self.invites.Invites(self.db).create(self.admin)
        client, _, _ = self.join(token)
        for path in ("/", "/apps/recipes", "/apps/assistant", "/logbook"):
            response = client.get(path, follow_redirects=False)
            self.assertEqual((path, response.status_code, response.headers.get("location")),
                             (path, 303, "/apps/trainer"))
        self.assertEqual(client.get("/api/projects").status_code, 403)
        self.assertEqual(client.get("/apps/trainer/week").status_code, 200)
        self.assertEqual(client.get("/apps/trainer/invites").status_code, 404)   # admins make invites

    def test_bad_details_and_bad_links(self):
        token = self.invites.Invites(self.db).create(self.admin)
        response = self.join(token, password="short")[1]
        self.assertIn("at least 8 characters", response.text)
        response = self.join(token, email=self.db.get_user_by_id(self.admin)["email"])[1]
        self.assertIn("already has an account", response.text)
        self.assertIsNotNone(self.invites.Invites(self.db).find(token))   # still unused
        self.assertIn("Ask for a new one", TestClient(self.api.app).get("/join/made-up").text)

    def test_admin_makes_and_cancels_invites(self):
        client = self.signed_in(self.admin)
        response = client.post("/apps/trainer/invites", data={"name": "Jo"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        page = client.get(response.headers["location"])
        self.assertIn("/join/", page.text)
        self.assertIn("Jo", page.text)
        invite_id = self.invites.Invites(self.db).listing()[0]["id"]
        client.post(f"/apps/trainer/invites/{invite_id}/cancel")
        self.assertEqual(self.invites.Invites(self.db).listing()[0]["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
