"""Studio #170 final synthetic pilot and private launch-checklist gate."""

import secrets
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient


class Studio170PilotGateTests(unittest.TestCase):
    def setUp(self):
        import api
        from database import Database

        self.api = api
        self.old_db = api.db
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio170-gate.db"))
        self.db.init()
        api.db = self.db
        self.admin = self.db.create_user("synthetic-owner@example.com", "Synthetic Owner", "x", "admin")

    def tearDown(self):
        self.api.db = self.old_db
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def signed_in_admin(self):
        client = TestClient(self.api.app)
        token = secrets.token_urlsafe(16)
        self.db.create_session(self.admin, self.api.hash_session_token(token),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def test_studio_170_private_launch_checklist_is_owner_only_and_persistent(self):
        client = self.signed_in_admin()
        page = client.get("/admin/members")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Private launch checklist", page.text)
        self.assertIn("no application or approval is required", page.text)
        self.assertIn("more than 10 requires review", page.text)
        self.assertIn("Do not invite a Strava athlete until capacity is confirmed", page.text)

        changed = client.post("/admin/launch-checklist/strava_capacity", data={"checked": "on"},
                              follow_redirects=False)
        self.assertEqual(changed.status_code, 303)
        row = self.db.connect().execute(
            "SELECT checked_at FROM pilot_launch_checks WHERE item_key='strava_capacity'"
        ).fetchone()
        self.assertTrue(row["checked_at"])
        self.assertIn("checked", client.get("/admin/members").text)

        anonymous = TestClient(self.api.app).post(
            "/admin/launch-checklist/strava_capacity", data={"checked": "on"}, follow_redirects=False
        )
        self.assertIn(anonymous.status_code, (302, 303, 401))


if __name__ == "__main__":
    unittest.main()
