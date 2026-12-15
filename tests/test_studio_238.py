"""Specific incremental spending proposals (Studio #238)."""

import tempfile
import unittest
from pathlib import Path

from apps.issues import intake
from apps.issues.store import Invalid, StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database


class Studio238Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.store = StudioStore(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def proposal(self, **changes):
        value = {"purpose": "Run a synthetic analysis", "amount": "25 maximum", "currency": "USD",
                 "cadence": "one-time", "alternatives": "Use the slower included tool",
                 "necessity": "Only the paid tool finishes within the test window"}
        value.update(changes)
        return value

    def file(self, **options):
        def create():
            return self.db.add_app_feedback_report(
                title="Specific expense", area="Studio", page_url="", page_title="",
                reporter_name="ChatGPT", reporter_email="", raw_feedback="Synthetic request")
        return intake.file_request(self.store, title="Specific expense", detail="Synthetic request", area="Studio",
                                   source="chatgpt", create=create, **options)

    def test_studio_238_missing_expense_details_cannot_create_an_approval(self):
        with self.assertRaisesRegex(Invalid, "missing: amount"):
            self.file(needs_ok=["money"], expense_proposal=self.proposal(amount=""))
        self.assertEqual([], self.store.reports("all"))

    def test_studio_238_expense_question_is_specific_and_has_no_approve_recommendation(self):
        result = self.file(needs_ok=["money"], expense_proposal=self.proposal())
        question = self.store.questions(result["report_id"])[0]
        self.assertEqual("", question["recommended"])
        self.assertEqual(["No, continue without spending", "Yes, approve this expense"], question["options"])
        for detail in ("Run a synthetic analysis", "25 maximum USD", "one-time",
                       "Use the slower included tool", "Only the paid tool finishes"):
            self.assertIn(detail, question["context"])

    def test_studio_238_denial_blocks_expense_but_no_cost_report_can_proceed(self):
        paid = self.file(needs_ok=["money"], expense_proposal=self.proposal())
        question = self.store.questions(paid["report_id"])[0]
        self.store.answer(question["id"], "No, continue without spending", by="curtis")
        builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        self.assertFalse(builds.report_eligibility(paid["report_id"])["eligible"])

        free = self.file(new_anyway="This version uses only existing infrastructure.")
        self.assertTrue(builds.report_eligibility(free["report_id"])["eligible"])

    def test_studio_238_only_exact_specific_approval_authorizes_spending(self):
        paid = self.file(needs_ok=["money"], expense_proposal=self.proposal())
        question = self.store.questions(paid["report_id"])[0]
        self.store.answer(question["id"], "Yes, approve spending", by="curtis")
        self.assertFalse(Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
                         .report_eligibility(paid["report_id"])["eligible"])

        second = self.file(new_anyway="A second synthetic expense.", needs_ok=["money"],
                           expense_proposal=self.proposal(amount="30 maximum"))
        question = self.store.questions(second["report_id"])[0]
        self.store.answer(question["id"], "Yes, approve this expense", by="curtis")
        self.assertTrue(Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
                        .report_eligibility(second["report_id"])["eligible"])


if __name__ == "__main__":
    unittest.main()
