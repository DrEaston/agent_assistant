"""A report whose build says it's blocked on another report isn't restarted every minute (Studio #176).
Made-up data only."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id

BLOCKED_REPLIES = [
    "Phase 3 is still blocked on Studio #174, so I did not change code or evaluate the history. I checked current "
    "main: phases 1 and 2 are present, PR #427's deploy succeeded, but no #174 fix has merged or deployed.",
    "Phase 3 remains blocked until report 174 fixes missing stimulus data and is live.",
    "Phase 3 remains blocked on the missing-data fix in Studio 174",
]


class Studio176BlockedReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "b.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.dispatched = []
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append, pr_state=lambda w: "open")
        self.studio = StudioStore(self.db)
        self.studio._conn()  # Studio's tables, as on the live site
        self.blocker = self.report("the missing-data fix")
        self.blocked = self.report("the comparison that needs it")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id, status) VALUES (?, 'x', 1, 'in_progress')",
            (title,))
        self.db._commit()
        return cur.lastrowid

    def start(self, report_id):
        chat = self.chats.create(f"Report {report_id}")["id"]
        return self.b.start(chat, "work", report_id=report_id, area="trainer", idle=True)

    def reply_blocked(self, build_id, text=None):
        text = text or BLOCKED_REPLIES[0].replace("174", str(self.blocker))
        return self.b.update(build_id, reply=text)

    def test_studio_176_detects_blocked_replies(self):
        for text in BLOCKED_REPLIES:
            self.assertEqual(chat_builds.blocked_on_reports(text, 146), [174], text)
        self.assertEqual(chat_builds.blocked_on_reports("Done. Once PR #431 is merged it is live.", 146), [])
        self.assertEqual(chat_builds.blocked_on_reports("Phase 2 is blocked on report #146 itself.", 146), [])
        self.assertEqual(chat_builds.blocked_on_reports("The next phase is ready to start; #174 was blocking.", 146),
                         [])
        self.assertEqual(chat_builds.blocked_on_reports("I fixed what #174 describes.", 146), [])

    def test_studio_176_blocked_reply_records_the_prerequisite(self):
        build = self.start(self.blocked)["id"]
        row = self.reply_blocked(build)
        self.assertEqual(row["outcome"], "blocked_on_report")
        self.assertEqual(row["blocked_on"], str(self.blocker))
        self.assertTrue(row["nothing_built"])
        report = self.studio.report(self.blocked)
        self.assertEqual(report["after"], [self.blocker])
        self.assertEqual(report["blocked_by"], [self.blocker])
        self.assertIn(f"said it's blocked on #{self.blocker}", str(report["history"]))
        self.assertFalse(self.b.report_eligible(self.blocked))

    def test_studio_176_existing_after_is_kept_and_unknown_reports_ignored(self):
        older = self.report("an older prerequisite")
        self.studio.set_order(self.blocked, priority="high", after=[older])
        build = self.start(self.blocked)["id"]
        self.reply_blocked(build, f"Blocked on Studio #{self.blocker} and on #9999, so I changed nothing.")
        report = self.studio.report(self.blocked)
        self.assertEqual(report["after"], sorted([older, self.blocker]))
        self.assertEqual(report["priority"], "high")
        self.assertEqual(self.b._row(build)["blocked_on"], str(self.blocker))

    def test_studio_176_replay_starts_the_blocked_report_once(self):
        """Builds 421-430: ten blocked replies a minute apart. The picker starts the report once, then leaves it."""
        started = []

        def start_report(report_id):
            build = self.start(report_id)
            if build["status"] == "starting":
                started.append(build["id"])
                return True
            return False

        for _ in range(10):
            self.b.idle_pick(1, [{"id": self.blocked, "area": "Trainer"}], start_report, [], lambda *a: False)
            if started and self.b._row(started[-1])["status"] in ("starting", "working"):
                self.reply_blocked(started[-1])
        self.assertEqual(len(started), 1)

    def test_studio_176_eligible_again_once_the_blocker_is_done_or_after_an_hour(self):
        build = self.start(self.blocked)["id"]
        self.reply_blocked(build)
        self.assertFalse(self.b.report_eligible(self.blocked))
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                                  (time.time() - 2 * 3600, build))
        self.db._commit()
        self.assertTrue(self.b.report_eligible(self.blocked))
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?", (time.time(), build))
        self.db._commit()
        self.assertFalse(self.b.report_eligible(self.blocked))
        self.db.connect().execute("UPDATE app_feedback_reports SET status = 'done' WHERE id = ?", (self.blocker,))
        self.db._commit()
        self.assertTrue(self.b.report_eligible(self.blocked))
        self.assertEqual(self.studio.report(self.blocked)["blocked_by"], [])

    def test_studio_176_an_older_running_build_keeps_the_report_out(self):
        """Build 421 kept working while 422-430 replied: a newer reply doesn't make the report free to start."""
        first = self.start(self.blocked)["id"]
        self.b._set(first, status="working")
        newer = self.chats.create("again")["id"]
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, report_id, created_at, updated_at) "
            "VALUES (?, 1, 'work', 'replied', ?, ?, ?)", (newer, self.blocked, time.time(), time.time()))
        self.db._commit()
        self.assertFalse(self.b.report_eligible(self.blocked))
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                                  (time.time() - 3600, first))
        self.db._commit()
        self.assertTrue(self.b.report_eligible(self.blocked))  # stale: stop_unresponsive closes it, not a blocker


if __name__ == "__main__":
    unittest.main()
