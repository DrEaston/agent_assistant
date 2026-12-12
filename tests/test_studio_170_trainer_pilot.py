"""Studio #170 named Trainer onboarding and immediate removal gate."""

import secrets
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient


class Studio170TrainerPilotTests(unittest.TestCase):
    def setUp(self):
        import api
        from apps.trainer import routes
        from core.invitations import Invitations
        from database import Database

        self.api = api
        self.routes = routes
        self.old_db = api.db
        self.old_routes_db = routes._state.get("db")
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio170-trainer.db"))
        self.db.init()
        api.db = self.db
        routes.configure(self.db)
        self.invites = Invitations(self.db)
        suffix = uuid.uuid4().hex[:8]
        self.admin = self.db.create_user(f"owner-{suffix}@example.com", "Owner", "x", "admin")
        self.email = f"athlete-{suffix}@example.com"
        self.athlete = self.db.create_user(self.email, "Athlete", "x")

    def tearDown(self):
        self.api.db = self.old_db
        self.routes.configure(self.old_routes_db)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def signed_in(self):
        client = TestClient(self.api.app)
        token = secrets.token_urlsafe(16)
        self.db.create_session(self.athlete, self.api.hash_session_token(token),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_studio_170_named_trainer_invite_starts_existing_consent_flow(self):
        from apps.trainer import onboarding

        made = self.invites.create("trainer", self.email, "Athlete", self.admin)
        client = self.signed_in()
        response = client.post(
            f"/join/{made['token']}",
            data={"name": "Athlete", "email": self.email, "password": ""},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/apps/trainer/welcome")
        page = client.get("/apps/trainer/welcome")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Choose your source and consent", page.text)
        record = onboarding.Onboarding(self.db).get(self.athlete)
        self.assertIsNotNone(record["invite_id"])
        self.assertEqual(record["connection_state"], "invited")
        self.assertFalse(record["privacy_accepted_at"])
        self.assertEqual(client.get("/apps/recipes", follow_redirects=False).status_code, 303)

    def test_studio_170_trainer_removal_disconnects_providers_coaches_and_sessions(self):
        from apps.trainer import coach, onboarding
        from database import reset_current_user_id, set_current_user_id

        made = self.invites.create("trainer", self.email, "Athlete", self.admin)
        accepted = self.invites.accept(made["token"], self.email, self.athlete)
        records = onboarding.Onboarding(self.db)
        records.invited(self.athlete, accepted["id"])
        records.accept(self.athlete, "strava", True, True)
        client = self.signed_in()
        coach_id = self.db.create_user(f"coach-{uuid.uuid4().hex[:8]}@example.com", "Coach", "x")
        token = set_current_user_id(self.athlete)
        try:
            coach_token = coach.CoachStore(self.db).invite()
        finally:
            reset_current_user_id(token)
        token = set_current_user_id(coach_id)
        try:
            coach.CoachStore(self.db).accept(coach_token)
        finally:
            reset_current_user_id(token)

        coros_client, strava_client = Mock(), Mock()
        onboarding.deactivate(self.db, self.athlete, coros_client, strava_client)
        membership = next(row for row in self.invites.list()["memberships"] if row["user_id"] == self.athlete)
        self.invites.deactivate(membership["id"])

        coros_client.disconnect.assert_called_once_with(self.athlete)
        strava_client.disconnect.assert_called_once_with(self.athlete)
        link = self.db.connect().execute("SELECT status FROM tr_coach_links WHERE athlete_id=?",
                                         (self.athlete,)).fetchone()
        self.assertEqual(link["status"], "ended")
        self.assertEqual(records.get(self.athlete)["connection_state"], "revoked")
        self.assertEqual(client.get("/apps/trainer", follow_redirects=False).status_code, 303)


if __name__ == "__main__":
    unittest.main()
