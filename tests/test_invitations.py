import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core.invitations import Invitations, InvalidInvite
from database import Database


class NamedInvitationTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "test.db"))
        self.db.init()
        self.admin = self.db.create_user("owner@example.com", "Owner", "x", "admin")
        self.person = self.db.create_user("cook@example.com", "Cook", "x")
        self.store = Invitations(self.db)
        self.now = datetime(2026, 12, 11, 12)

    def test_token_is_hashed_bound_to_email_and_single_use(self):
        made = self.store.create("kitchen", "Cook@Example.com", "Cook", self.admin, now=self.now)
        row = self.db.connect().execute("SELECT * FROM named_invitations").fetchone()
        self.assertNotEqual(row["token_hash"], made["token"])
        with self.assertRaises(InvalidInvite):
            self.store.accept(made["token"], "other@example.com", self.person, now=self.now)
        accepted = self.store.accept(made["token"], "cook@example.com", self.person, now=self.now)
        self.assertEqual(accepted["app"], "kitchen")
        self.assertIsNone(self.store.inspect(made["token"], self.now))
        with self.assertRaises(InvalidInvite):
            self.store.accept(made["token"], "cook@example.com", self.person, now=self.now)

    def test_expiry_and_revocation_stop_acceptance(self):
        expired = self.store.create("trainer", "cook@example.com", "Cook", self.admin, now=self.now)
        self.assertIsNone(self.store.inspect(expired["token"], self.now + timedelta(days=8)))
        live = self.store.create("trainer", "cook@example.com", "Cook", self.admin, now=self.now)
        self.assertTrue(self.store.revoke(live["id"], self.now))
        self.assertIsNone(self.store.inspect(live["token"], self.now))

    def test_reinvite_reactivates_same_space_and_deactivation_revokes_sessions(self):
        first = self.store.create("kitchen", "cook@example.com", "Cook", self.admin, now=self.now)
        self.store.accept(first["token"], "cook@example.com", self.person, now=self.now)
        membership = self.store.list(self.now)["memberships"][0]
        self.db.create_session(self.person, "session", "2099-01-01")
        self.store.deactivate(membership["id"], self.now)
        self.assertIsNone(self.db.get_session_user("session", "2026-01-01"))
        second = self.store.create("kitchen", "cook@example.com", "Cook", self.admin, now=self.now)
        self.store.accept(second["token"], "cook@example.com", self.person, now=self.now)
        memberships = self.store.list(self.now)["memberships"]
        self.assertEqual(len(memberships), 1)
        self.assertEqual(memberships[0]["status"], "active")

    def test_failed_email_attempts_are_rate_limited(self):
        made = self.store.create("trainer", "cook@example.com", "Cook", self.admin, now=self.now)
        for _ in range(8):
            with self.assertRaisesRegex(InvalidInvite, "email address"):
                self.store.accept(made["token"], "wrong@example.com", self.person, now=self.now)
        with self.assertRaisesRegex(InvalidInvite, "Too many attempts"):
            self.store.accept(made["token"], "cook@example.com", self.person, now=self.now)


if __name__ == "__main__":
    unittest.main()
