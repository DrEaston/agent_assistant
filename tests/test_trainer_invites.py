"""Inviting runners (apps/trainer/invites.py): one link per friend, used once, runs out, can be cancelled."""

import tempfile
import unittest
from pathlib import Path

from apps.trainer import invites
from database import Database


class InviteTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.curtis = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        self.inv = invites.Invites(self.db)

    def test_a_link_works_once(self):
        token = self.inv.create(self.curtis, "Sam")
        self.assertEqual(self.inv.find(token)["name"], "Sam")
        sam = self.db.create_user("sam@example.com", "Sam R", "x", invites.RUNNER_ROLE)
        self.assertTrue(self.inv.use(token, sam))
        self.assertIsNone(self.inv.find(token))
        self.assertFalse(self.inv.use(token, sam))
        [row] = self.inv.listing()
        self.assertEqual((row["state"], row["used_email"]), ("joined", "sam@example.com"))

    def test_only_the_hash_is_kept(self):
        token = self.inv.create(self.curtis)
        stored = self.db.connect().execute("SELECT token_hash FROM tr_invites").fetchone()[0]
        self.assertNotIn(token, stored)

    def test_cancelled_and_expired_links_stop_working(self):
        a, b = self.inv.create(self.curtis, "A"), self.inv.create(self.curtis, "B")
        self.inv.revoke(self.inv.find(a)["id"])
        self.db.connect().execute("UPDATE tr_invites SET expires_at = '2020-01-01' WHERE name = 'B'")
        self.db.connect().commit()
        self.assertIsNone(self.inv.find(a))
        self.assertIsNone(self.inv.find(b))
        self.assertEqual({r["name"]: r["state"] for r in self.inv.listing()}, {"A": "cancelled", "B": "expired"})

    def test_made_up_links_find_nothing(self):
        self.assertIsNone(self.inv.find("nope"))
        self.assertIsNone(self.inv.find(""))
        self.assertIsNone(self.inv.find("x" * 500))


if __name__ == "__main__":
    unittest.main()
