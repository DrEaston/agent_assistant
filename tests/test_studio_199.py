"""notify_me: any assistant can push him a short note (Studio #199). Made-up notes only."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.connector.tools import ToolError
from core.notify import connector, push as push_module
from core.notify import routes as notify_routes
from core.notify import store as store_module
from database import Database, reset_current_user_id, set_current_user_id

NOON = 1797188400.0  # 2026-12-13 12:00 in Phoenix: outside quiet hours


class Studio199NotifyMeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "notify.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.sent = []
        old = dict(notify_routes._state)
        self.addCleanup(notify_routes._state.update, old)
        notify_routes.configure(self.db, sender=lambda sub, payload: self.sent.append(payload) or 201)
        self.store = notify_routes.store()
        self.store.after_post = None  # pushes go out through send_due below, at a chosen time
        self.push = notify_routes._state["push"]
        self.push.subscribe(1, {"endpoint": "https://push.example/1", "keys": {"p256dh": "k", "auth": "a"}})
        patcher = mock.patch.object(push_module, "available", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Only notify's own clock moves, so nothing else in the run sees a frozen time.
        fake_time = mock.Mock()
        self.clock = fake_time.time
        self.clock.return_value = NOON
        for module in (connector, store_module):
            patcher = mock.patch.object(module, "time", fake_time)
            patcher.start()
            self.addCleanup(patcher.stop)

    def note(self, when, *args, **kwargs):
        """notify_me for person 1 with the clock reading `when`."""
        self.clock.return_value = when
        return connector.notify(1, *args, **kwargs)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_199_a_note_lands_in_for_you_and_pushes_with_its_link(self):
        out = self.note(NOON, "The installer is waiting for you to press Enter", "/studio/now", sender="claude")
        self.assertTrue(out["pushed"])
        item = self.store.posted(1)[0]
        self.assertEqual("Claude: The installer is waiting for you to press Enter", item["title"])
        self.assertEqual("/studio/now", item["url"])
        self.assertIn("From Claude", item["body"])
        self.assertEqual(1, self.push.send_due(now=NOON))
        self.assertIn('"url": "/studio/now"', self.sent[0])
        self.assertIn("press Enter", self.sent[0])

    def test_studio_199_one_push_per_sender_every_five_minutes_and_repeats_collapse(self):
        first = self.note(NOON, "First note", sender="chatgpt")
        again = self.note(NOON + 10, "first   NOTE", sender="chatgpt")
        second = self.note(NOON + 60, "Second note", sender="chatgpt")
        other = self.note(NOON + 61, "From another assistant", sender="codex")
        later = self.note(NOON + 6 * 60, "Third note", sender="chatgpt")
        self.assertEqual((True, False), (first["pushed"], first["collapsed"]))
        self.assertEqual((first["id"], True, False), (again["id"], again["collapsed"], again["pushed"]))
        self.assertFalse(second["pushed"])
        self.assertTrue(other["pushed"])
        self.assertTrue(later["pushed"])
        titles = [i["title"] for i in self.store.posted(1)]
        self.assertEqual(4, len(titles))  # extras still land in For you
        self.assertIn("ChatGPT: Second note", titles)

    def test_studio_199_urgent_skips_the_wait_but_not_quiet_hours(self):
        self.note(NOON, "Normal note", sender="duet")
        urgent = self.note(NOON + 90, "Urgent note", urgency="now", sender="duet")
        self.assertTrue(urgent["pushed"])
        self.assertFalse(self.note(NOON + 100, "Too soon", urgency="now", sender="duet")["pushed"])
        night = NOON + 11 * 3600  # 11 PM in Phoenix
        self.assertEqual(0, self.push.send_due(now=night))
        self.assertEqual(2, self.push.send_due(now=NOON + 19 * 3600))  # 7 AM: both waiting pushes go

    def test_studio_199_a_cleared_note_can_be_sent_again(self):
        first = self.note(NOON, "Deploy finished")
        self.store.dismiss(1, first["id"])
        again = self.note(NOON + 600, "Deploy finished")
        self.assertNotEqual(first["id"], again["id"])
        self.assertFalse(again["collapsed"])

    def test_studio_199_bad_input_is_refused_and_long_notes_are_cut(self):
        for args in ({"message": ""}, {"message": "x", "link": "javascript:alert(1)"},
                     {"message": "x", "link": "//evil.example"}, {"message": "x", "urgency": "panic"},
                     {"message": "x", "sender": "someone"}):
            with self.assertRaises(ToolError):
                connector.notify_me(args)
        out = connector.notify_me({"message": "y" * 500, "link": "https://example.com/page", "sender": "claude"})
        self.assertTrue(out["posted"])
        item = self.store.posted(1)[0]
        self.assertLessEqual(len(item["title"]), len("Claude: ") + connector.MAX_MESSAGE)
        self.assertEqual("https://example.com/page", item["url"])

    def test_studio_199_the_tool_is_on_the_connector(self):
        names = [t["name"] for t in connector.tools().list()]
        self.assertEqual(["notify_me", "notify_dismiss", "notify_answers"], names)
        import api

        self.assertIn("notify_me", [t["name"] for ts in api.CONNECTOR_TOOLSETS for t in ts.list()])


if __name__ == "__main__":
    unittest.main()
