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
        token = self.invites.Invites(self.db).new_link(self.admin)
        page = TestClient(self.api.app).get(f"/join/{token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'action="/join/{token}"', page.text)
        client, response, email = self.join(token)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/apps/trainer/welcome")
        self.assertEqual(self.db.get_user_by_email(email)["role"], "runner")
        welcome = client.get("/apps/trainer/welcome")
        self.assertEqual(welcome.status_code, 200)
        self.assertIn("Choose your source and consent", welcome.text)
        self.assertNotIn('href="/apps/trainer/coros/connect"', welcome.text)
        self.assertIn("Log out", welcome.text)          # the runner bar, not the household dock
        self.assertNotIn("/apps/recipes", welcome.text)
        self.assertEqual(self.join(token)[1].status_code, 303)   # a second friend joins with the same link
        self.invites.Invites(self.db).turn_off()
        off = self.join(token)[1]
        self.assertEqual(off.status_code, 200)
        self.assertIn("Ask for a new one", off.text)

    def test_invited_athlete_consent_is_affirmative_versioned_and_durable(self):
        from apps.trainer import onboarding

        token = self.invites.Invites(self.db).new_link(self.admin)
        invite_id = self.invites.Invites(self.db).find(token)["id"]
        client, _, email = self.join(token)
        user_id = self.db.get_user_by_email(email)["id"]
        record = onboarding.Onboarding(self.db).get(user_id)
        self.assertEqual(record["invite_id"], invite_id)
        self.assertIsNone(record["privacy_accepted_at"])
        self.assertEqual(record["connection_state"], "invited")

        refused = client.post("/apps/trainer/welcome/consent", data={"provider": "coros", "privacy": "yes"})
        self.assertIn("Accept both", refused.text)
        self.assertIsNone(onboarding.Onboarding(self.db).get(user_id)["privacy_accepted_at"])

        accepted = client.post("/apps/trainer/welcome/consent", data={
            "provider": "strava", "privacy": "yes", "terms": "yes"
        }, follow_redirects=False)
        self.assertEqual(accepted.status_code, 303)
        record = onboarding.Onboarding(self.db).get(user_id)
        self.assertEqual(record["privacy_version"], onboarding.PRIVACY_VERSION)
        self.assertEqual(record["terms_version"], onboarding.TERMS_VERSION)
        self.assertEqual(record["selected_provider"], "strava")
        self.assertEqual(record["connection_state"], "consented")
        welcome = client.get("/apps/trainer/welcome")
        self.assertIn("Connect STRAVA", welcome.text)
        self.assertIn('href="/apps/trainer/strava/connect"', welcome.text)

    def test_invited_athlete_cannot_start_provider_oauth_before_matching_consent(self):
        token = self.invites.Invites(self.db).new_link(self.admin)
        client, _, _ = self.join(token)
        blocked = client.get("/apps/trainer/coros/connect", follow_redirects=False)
        self.assertEqual(blocked.status_code, 303)
        self.assertIn("/apps/trainer/welcome", blocked.headers["location"])
        client.post("/apps/trainer/welcome/consent", data={
            "provider": "strava", "privacy": "yes", "terms": "yes"
        })
        still_blocked = client.get("/apps/trainer/coros/connect", follow_redirects=False)
        self.assertEqual(still_blocked.status_code, 303)
        self.assertIn("/apps/trainer/welcome", still_blocked.headers["location"])

    def test_studio_143_source_policy_and_provider_identity_fail_closed(self):
        from apps.trainer import onboarding, source_policy, strava

        self.assertTrue(source_policy.allows("coros", "ai"))
        self.assertTrue(source_policy.allows("strava", "owner_calculation"))
        self.assertFalse(source_policy.allows("strava", "ai"))
        self.assertFalse(source_policy.allows("strava", "coach"))
        self.assertFalse(source_policy.allows("future-provider", "store"))

        first_token = self.invites.Invites(self.db).new_link(self.admin)
        first_client, _, first_email = self.join(first_token)
        first_id = self.db.get_user_by_email(first_email)["id"]
        first_client.post("/apps/trainer/welcome/consent", data={
            "provider": "strava", "privacy": "yes", "terms": "yes"
        })
        records = onboarding.Onboarding(self.db)
        nonce = records.begin_oauth(first_id, "strava")
        state = strava.oauth_state(first_id, "secret", nonce)
        self.assertTrue(strava.check_oauth_state(state, first_id, "secret", nonce))
        self.assertTrue(records.consume_oauth(first_id, "strava", nonce))
        self.assertFalse(records.consume_oauth(first_id, "strava", nonce))  # replay
        provider_id = "synthetic-" + uuid.uuid4().hex
        records.connected(first_id, "strava", provider_id)

        second_token = self.invites.Invites(self.db).new_link(self.admin)
        second_client, _, second_email = self.join(second_token)
        second_id = self.db.get_user_by_email(second_email)["id"]
        second_client.post("/apps/trainer/welcome/consent", data={
            "provider": "strava", "privacy": "yes", "terms": "yes"
        })
        with self.assertRaisesRegex(ValueError, "already linked"):
            records.connected(second_id, "strava", provider_id)
        records.revoked(first_id, "strava")
        self.assertEqual(records.get(first_id)["connection_state"], "revoked")

    def test_a_new_runner_overview_says_no_runs_yet(self):
        token = self.invites.Invites(self.db).new_link(self.admin)
        client, _, _ = self.join(token)
        page = client.get("/apps/trainer")
        self.assertEqual(page.status_code, 200)
        self.assertIn("No runs yet.", page.text)
        self.assertNotIn("Aerobic fitness", page.text)
        self.assertNotIn("Race predictions", page.text)

    def test_a_runner_only_opens_trainer(self):
        token = self.invites.Invites(self.db).new_link(self.admin)
        client, _, _ = self.join(token)
        for path in ("/", "/apps/recipes", "/apps/assistant", "/logbook"):
            response = client.get(path, follow_redirects=False)
            self.assertEqual((path, response.status_code, response.headers.get("location")),
                             (path, 303, "/apps/trainer"))
        self.assertEqual(client.get("/api/projects").status_code, 403)
        self.assertEqual(client.get("/apps/trainer/week").status_code, 200)
        self.assertEqual(client.get("/apps/trainer/invites").status_code, 404)   # admins make invites

    def test_bad_details_and_bad_links(self):
        token = self.invites.Invites(self.db).new_link(self.admin)
        response = self.join(token, password="short")[1]
        self.assertIn("at least 8 characters", response.text)
        response = self.join(token, email=self.db.get_user_by_id(self.admin)["email"])[1]
        self.assertIn("already has an account", response.text)
        self.assertIsNotNone(self.invites.Invites(self.db).find(token))   # still unused
        self.assertIn("Ask for a new one", TestClient(self.api.app).get("/join/made-up").text)

    def test_admin_makes_and_turns_off_the_link(self):
        client = self.signed_in(self.admin)
        response = client.post("/apps/trainer/invites", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        token = self.invites.Invites(self.db).current()["token"]
        self.assertIn(f"/join/{token}", client.get("/apps/trainer/invites").text)
        client.post("/apps/trainer/invites/off")
        self.assertIsNone(self.invites.Invites(self.db).current())
        self.assertIn("Joining is off", client.get("/apps/trainer/invites").text)

if __name__ == "__main__":
    unittest.main()
