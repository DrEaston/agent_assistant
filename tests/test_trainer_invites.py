"""The join link (apps/trainer/invites.py): anyone can use it until it's turned off or replaced."""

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

    def test_one_link_lets_many_people_join(self):
        token = self.inv.new_link(self.curtis)
        for n in range(3):
            user = self.db.create_user(f"r{n}@example.com", f"Runner {n}", "x", invites.RUNNER_ROLE)
            self.assertTrue(self.inv.use(token, user))
        self.assertIsNotNone(self.inv.find(token))
        self.assertEqual(len(self.inv.joined()), 3)

    def test_a_new_link_replaces_the_old_one(self):
        old = self.inv.new_link(self.curtis)
        new = self.inv.new_link(self.curtis)
        self.assertIsNone(self.inv.find(old))
        self.assertEqual(self.inv.current()["token"], new)

    def test_turned_off(self):
        token = self.inv.new_link(self.curtis)
        self.inv.turn_off()
        self.assertIsNone(self.inv.find(token))
        self.assertIsNone(self.inv.current())
        self.assertFalse(self.inv.use(token, self.curtis))

    def test_made_up_links_find_nothing(self):
        self.inv.new_link(self.curtis)
        for token in ("nope", "", "x" * 500):
            self.assertIsNone(self.inv.find(token))


if __name__ == "__main__":
    unittest.main()
