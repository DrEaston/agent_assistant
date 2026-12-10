import tempfile
import unittest
from pathlib import Path

from apps.issues import intake
from apps.issues.store import Invalid, StudioStore
from database import Database


class StudioIntakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-intake.db"))
        self.db.init()
        self.store = StudioStore(self.db)

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, title, detail, area="Assistant"):
        return self.db.add_app_feedback_report(title=title, area=area, page_url="", page_title="",
                                               reporter_name="Claude", reporter_email="", raw_feedback=detail)

    def file(self, title, detail, **options):
        area = options.pop("area", "Assistant")
        return intake.file_request(
            self.store, title=title, detail=detail, area=area, source="chatgpt",
            create=lambda: self.add(title, detail, area), **options)

    def test_studio_139_duplicate_requires_explicit_merge_or_reasoned_override(self):
        existing = self.add(
            "[Claude] Studio tools enforce the filing rules (duplicates, order, notes, phases) "
            "instead of relying on instructions",
            "Stop assistants filing duplicate Studio work",
        )
        before = len(self.store.reports("active"))
        rejected = self.file(
            "[Claude] Studio tools enforce the filing rules (duplicate live check)",
            "Harmless live verification for the existing Studio report.",
        )
        self.assertFalse(rejected["created"])
        self.assertEqual(rejected["matches"][0]["id"], existing)
        self.assertEqual(len(self.store.reports("active")), before)

        merged = self.file("Studio tools enforce the filing rules", "Also enforce this for ChatGPT", add_to=existing)
        self.assertEqual(merged["merged_into"], existing)
        self.assertIn("Also enforce this for ChatGPT", str(self.store.report(existing)["history"]))

        created = self.file("Studio tools enforce the filing rules", "This is a separate connector experiment",
                            new_anyway="It exercises a separate connector.")
        self.assertTrue(created["created"])
        metadata = self.db.connect().execute(
            "SELECT new_anyway_reason FROM studio_intake_metadata WHERE report_id = ?",
            (created["report_id"],)).fetchone()
        self.assertEqual(metadata[0], "It exercises a separate connector.")

    def test_studio_139_orders_busy_areas_and_collision_wins_over_parallel_reason(self):
        first = self.add("Reconcile calendar events", "Unrelated active work")
        filed = self.file("Schedule background indexing", "Schedule background indexing safely")
        self.assertEqual(filed["after"], [first])
        self.assertEqual(self.store.report(filed["report_id"])["after"], [first])
        with self.assertRaisesRegex(Invalid, "cannot bypass"):
            self.file("Third Assistant change", "Rotate connector credentials safely", parallel_ok="Different module.")

    def test_studio_139_sensitive_work_creates_pending_curtis_questions(self):
        filed = self.file("Sensitive maintenance", "Needs explicit approval",
                          needs_ok=["money", "delete", "looks"])
        self.assertCountEqual(filed["pending_approval"], ["money", "delete", "looks"])
        self.assertEqual(len(self.store.pending_approvals(filed["report_id"])), 3)
        questions = self.store.questions(filed["report_id"])
        self.assertEqual(len(questions), 3)
        self.assertTrue(all(q["asked_by"] == "chatgpt" for q in questions))
        self.assertEqual(self.store.report(filed["report_id"])["status"], "waiting")

        # An assistant-authored equivalent is never Curtis's approval.
        with self.assertRaisesRegex(Invalid, "Only Curtis"):
            self.store.answer(questions[0]["id"], "Yes, approve spending", by="chatgpt")
        self.assertEqual(len(self.store.pending_approvals(filed["report_id"])), 3)
        self.store.answer(questions[1]["id"], "Yes, approve deletion", by="curtis")
        self.assertEqual(len(self.store.pending_approvals(filed["report_id"])), 2)

    def test_studio_139_override_reasons_are_required(self):
        with self.assertRaisesRegex(Invalid, "new_anyway"):
            self.file("Unique request", "Unique details", new_anyway="   ")
        with self.assertRaisesRegex(Invalid, "parallel_ok"):
            self.file("Unique request", "Unique details", parallel_ok="   ")
