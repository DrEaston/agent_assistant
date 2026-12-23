import tempfile
import unittest
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import api
from database import Database


class MembersDeleteTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "test.db"))
        self.db.init()
        self.admin_id = self.db.create_user("owner@example.com", "Owner", "hash", "admin")
        self.member_id = self.db.create_user("member@example.com", "Member", "hash")
        token = secrets.token_urlsafe(16)
        self.db.create_session(
            self.admin_id,
            api.hash_session_token(token),
            (datetime.utcnow() + timedelta(days=1)).isoformat(),
        )
        self.client = TestClient(api.app)
        self.client.cookies.set(api.SESSION_COOKIE_NAME, token)

    def test_members_are_collapsed_and_delete_is_in_details(self):
        with patch.object(api, "db", self.db):
            response = self.client.get("/admin/members")
        self.assertEqual(200, response.status_code)
        self.assertIn("<details>", response.text)
        self.assertIn(f'/admin/members/{self.member_id}/delete', response.text)
        self.assertNotIn(f'/admin/members/{self.admin_id}/delete', response.text)

    def test_delete_requires_matching_email_and_removes_linked_rows(self):
        conn = self.db.connect()
        conn.execute("CREATE TABLE extra_member_data (id INTEGER PRIMARY KEY, user_id INTEGER, value TEXT)")
        conn.execute("INSERT INTO extra_member_data (user_id, value) VALUES (?, 'private')", (self.member_id,))
        conn.execute("CREATE TABLE named_invitations (id INTEGER PRIMARY KEY, normalized_email TEXT)")
        conn.execute("INSERT INTO named_invitations (normalized_email) VALUES ('member@example.com')")
        self.db._commit()
        with patch.object(api, "db", self.db):
            wrong = self.client.post(f"/admin/members/{self.member_id}/delete", data={"confirm_email": "wrong@example.com"})
            self.assertEqual(400, wrong.status_code)
            self.assertIsNotNone(self.db.get_user_by_id(self.member_id))
            deleted = self.client.post(f"/admin/members/{self.member_id}/delete", data={"confirm_email": "MEMBER@example.com"}, follow_redirects=False)
        self.assertEqual(303, deleted.status_code)
        self.assertIsNone(self.db.get_user_by_id(self.member_id))
        self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM extra_member_data").fetchone()[0])
        self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM named_invitations").fetchone()[0])

    def test_admin_cannot_delete_self(self):
        with patch.object(api, "db", self.db):
            response = self.client.post(f"/admin/members/{self.admin_id}/delete", data={"confirm_email": "owner@example.com"})
        self.assertEqual(400, response.status_code)


if __name__ == "__main__":
    unittest.main()
