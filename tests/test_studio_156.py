"""Exact approval provenance and fenced plan replies (Studio #156)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import intake, routes
from apps.issues.store import Invalid, StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio156Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.store = StudioStore(self.db)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title="Synthetic approval"):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, area, user_id) VALUES (?, ?, 'Assistant', 1)",
            (title, "A synthetic request"))
        self.db._commit()
        return cur.lastrowid

    def test_studio_156_connector_answer_is_attributed_and_cannot_approve(self):
        report = self.report()
        question = self.store.require_approvals(report, ["money"])[0]
        with mock.patch.object(routes, "store", return_value=self.store), \
                mock.patch.object(routes, "_notify", return_value=None), \
                mock.patch.object(routes, "_start_after_last_answer", return_value={"started": False, "queued": False}):
            with self.assertRaisesRegex(Invalid, "Only Curtis"):
                routes.answer_question(question["question_id"], "Yes, approve spending", by="claude")
        self.assertTrue(self.store.question(question["question_id"])["open"])

        ordinary = self.store.ask(report, "Which ordinary option?", ["One", "Two"])
        with mock.patch.object(routes, "store", return_value=self.store), \
                mock.patch.object(routes, "_notify", return_value=None), \
                mock.patch.object(routes, "_start_after_last_answer", return_value={"started": False, "queued": False}):
            routes.answer_question(ordinary["id"], "One", by="chatgpt")
        self.assertEqual(self.store.question(ordinary["id"])["answered_by"], "chatgpt")

    def test_studio_156_only_exact_approve_option_approves(self):
        report = self.report()
        requirement = self.store.require_approvals(report, ["delete"])[0]
        self.store.answer(requirement["question_id"], "Yes, approve deletion (but not today)", by="curtis")
        self.assertEqual(self.store.pending_approvals(report)[0]["state"], "denied")

        second = self.report("Another approval")
        requirement = self.store.require_approvals(second, ["delete"])[0]
        self.store.answer(requirement["question_id"], "Yes, approve deletion", by="curtis")
        self.assertEqual(self.store.pending_approvals(second), [])

    def test_studio_156_merged_sensitive_request_creates_gate(self):
        report = self.report("Spend money safely")
        result = intake.file_request(
            self.store, title="Spend money safely", detail="Spend money safely for the same exact request.",
            area="Assistant", source="chatgpt", create=lambda: self.report("unused"),
            add_to=report, needs_ok=["money"], expense_proposal={
                "purpose": "Synthetic service", "amount": "10 maximum", "currency": "USD",
                "cadence": "one-time", "alternatives": "Use the existing subscription",
                "necessity": "The paid path is faster"})
        self.assertEqual(result["pending_approval"], ["money"])
        self.assertEqual(self.store.pending_approvals(report)[0]["approval_class"], "money")

    def test_studio_156_stopped_callback_cannot_advance_phase(self):
        report = self.report("Plan")
        chat = self.chats.create("Synthetic")
        build = self.builds.start(chat["id"], "work", report_id=report)
        phases = [{"key": "one", "title": "One"}, {"key": "two", "title": "Two"}]
        self.assertEqual(self.builds.record_phase_reply(build["id"], phases, [], "one"), "")
        self.builds._set(build["id"], status="stopped")
        self.assertEqual(self.builds.record_phase_reply(build["id"], None, ["one"], "two"), "")
        self.assertEqual(self.builds.plan_progress(report)["completed"], 0)
        self.assertFalse(self.builds.report_plan_complete(report))


if __name__ == "__main__":
    unittest.main()
