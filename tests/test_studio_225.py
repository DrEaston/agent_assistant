"""notify_me questions with answer buttons, and repeat-note dedup (Studio #225). Made-up notes only."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.connector.tools import ToolError
from core.notify import connector
from core.notify import routes as notify_routes
from database import Database, reset_current_user_id, set_current_user_id


class Studio225Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "notify.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        old = dict(notify_routes._state)
        self.addCleanup(notify_routes._state.update, old)
        notify_routes.configure(self.db, sender=lambda sub, payload: 201)
        self.store = notify_routes.store()
        self.store.after_post = None

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def ask(self, **extra):
        args = {"message": "Did this one buzz your phone?", "options": ["Yes", "No"], "sender": "duet",
                "reply_to": "worker-7"}
        args.update(extra)
        return connector.notify_me(args)

    def test_studio_225_a_tap_clears_the_note_and_the_asker_reads_it_once(self):
        out = self.ask()
        item = self.store.posted(1)[0]
        self.assertEqual(["Yes", "No"], item["option_list"])
        self.assertFalse(self.store.answer(1, out["id"], "Maybe"))  # not one of the buttons
        self.assertEqual(1, len(self.store.posted(1)))
        self.assertTrue(self.store.answer(1, out["id"], "Yes"))
        self.assertEqual([], self.store.posted(1))
        self.assertFalse(self.store.answer(1, out["id"], "No"))  # already answered
        got = connector.notify_answers({"sender": "duet", "reply_to": "worker-7"})["answers"]
        self.assertEqual([("Yes", "duet", "worker-7")], [(a["answer"], a["sender"], a["reply_to"]) for a in got])
        self.assertEqual([], connector.notify_answers({"sender": "duet"})["answers"])
        self.assertEqual(1, len(connector.notify_answers({"include_read": True})["answers"]))
        self.assertEqual([], connector.notify_answers({"sender": "codex", "include_read": True})["answers"])

    def test_studio_225_a_plain_note_has_no_buttons_and_options_are_checked(self):
        connector.notify_me({"message": "Plain note"})
        self.assertEqual([], self.store.posted(1)[0]["option_list"])
        for options in (["Only one"], ["a", "b", "c", "d", "e"], ["same", "same"], "Yes"):
            with self.assertRaises(ToolError):
                self.ask(message="Bad " + str(options), options=options)

    def test_studio_225_same_words_with_different_link_or_options_are_different_notes(self):
        a = connector.notify(1, "Check this", "/studio/now")
        b = connector.notify(1, "Check this", "/studio/queue")
        c = connector.notify(1, "Check this", "/studio/now", urgency="now")
        d = self.ask(message="Check this", sender="claude")
        self.assertEqual(4, len({a["id"], b["id"], c["id"], d["id"]}))
        self.assertTrue(connector.notify(1, "Check this", "/studio/now")["collapsed"])

    def test_studio_225_repeats_after_clearing_never_duplicate_or_vanish(self):
        first = connector.notify(1, "Deploy finished")
        self.store.dismiss(1, first["id"])
        with mock.patch.object(connector.time, "time", return_value=1800000000.0):
            second = connector.notify(1, "Deploy finished")
            self.store.dismiss(1, second["id"])
            third = connector.notify(1, "Deploy finished")  # same second as the second note's key
        self.assertEqual(3, len({first["id"], second["id"], third["id"]}))
        self.assertTrue(all(isinstance(x["id"], int) for x in (second, third)))
        again = connector.notify(1, "Deploy finished")  # the third is still open
        self.assertTrue(again["collapsed"])
        self.assertEqual(third["id"], again["id"])
        self.assertEqual(1, len(self.store.posted(1, now=1900000000.0)))

    def test_studio_225_push_body_link_opens_the_for_you_page(self):
        self.assertIn("/apps/assistant/for-you", [route.path for route in notify_routes.router.routes])
        response = notify_routes.assistant_for_you_page()
        self.assertEqual(307, response.status_code)
        self.assertEqual("/notifications", response.headers["location"])
        click = notify_routes.SERVICE_WORKER.split('"notificationclick"', 1)[1]
        self.assertIn("new URL((event.notification.data", click)
        self.assertIn("self.location.origin", click)


if __name__ == "__main__":
    unittest.main()
