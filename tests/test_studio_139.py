"""Regression coverage for Studio #139's enforced filing and build rules."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class DeferredNoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-139.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.studio = StudioStore(self.db)
        self.studio._conn()
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda _: None)
        self.report_id = self.db.add_app_feedback_report(
            title="Deferred notes", area="Assistant", page_url="", page_title="", raw_feedback="test",
            reporter_name="Curtis", reporter_email="")

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def start(self):
        return self.builds.start(self.chats.create("Studio report")["id"], "work", report_id=self.report_id,
                                 area="Assistant")

    def test_studio_139_starting_and_working_notes_do_not_change_status_or_restart(self):
        build = self.start()
        self.studio.set_status(self.report_id, "in_progress", "worker lifecycle", internal_transition=True)
        for state in ("starting", "working"):
            self.builds._set(build["id"], status=state)
            result = self.studio.set_status(self.report_id, "open", f"note while {state}")
            self.assertTrue(result["saved_for_next_build"])
            self.assertTrue(result["status_unchanged"])
            self.assertEqual(self.studio.report(self.report_id)["status"], "in_progress")
            self.assertEqual(self.builds._row(build["id"])["status"], state)

    def test_studio_139_stopped_build_notes_reach_the_next_build_once_in_order(self):
        first = self.start()
        self.studio.add_note(self.report_id, "first new instruction")
        self.studio.add_note(self.report_id, "second new instruction")
        self.builds._set(first["id"], status="stopped")

        second = self.start()
        payload = self.builds.for_run(second["id"])
        self.assertEqual([n["note"] for n in payload["deferred_notes"]],
                         ["first new instruction", "second new instruction"])
        self.assertEqual(self.builds.for_run(second["id"])["deferred_notes"], payload["deferred_notes"])

        self.builds._set(second["id"], status="stopped")
        third = self.start()
        self.assertNotIn("deferred_notes", self.builds.for_run(third["id"]))


class ApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-139-approval.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.studio = StudioStore(self.db)
        self.studio._conn()
        self.chats = ChatStore(self.db)
        self.dispatched = []
        self.builds = Builds(self.db, self.chats, dispatch=self.dispatched.append)
        self.report_id = self.db.add_app_feedback_report(
            title="Approval gate", area="Assistant", page_url="", page_title="", raw_feedback="test",
            reporter_name="Curtis", reporter_email="")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def queued_build(self, model="claude"):
        chat = self.chats.create("Approval gate")
        build = self.builds.start(chat["id"], "work", report_id=self.report_id, area="Assistant")
        self.builds._set(build["id"], status="queued", model=model)
        return build["id"]

    def test_studio_139_pending_approval_blocks_cloud_start_and_picker(self):
        requirement = self.studio.require_approvals(self.report_id, ["looks"])[0]
        gate = self.builds.report_eligibility(self.report_id)
        self.assertFalse(gate["eligible"])
        self.assertEqual(gate["pending_approval"][0]["approval_class"], "looks")

        build_id = self.queued_build()
        self.builds.drain(1)
        self.assertEqual(self.builds._row(build_id)["status"], "queued")
        self.assertEqual(self.dispatched, [])

        with self.assertRaisesRegex(Exception, "Only Curtis"):
            self.studio.answer(requirement["question_id"], "Yes, approve the appearance change", by="assistant")
        self.assertFalse(self.builds.report_eligibility(self.report_id)["eligible"])

        self.studio.answer(requirement["question_id"], "Yes, approve the appearance change", by="curtis")
        self.assertTrue(self.builds.report_eligibility(self.report_id)["eligible"])
        self.builds.drain(1)
        self.assertEqual(self.builds._row(build_id)["status"], "starting")
        self.assertEqual(self.dispatched, [build_id])

    def test_studio_139_pending_approval_blocks_laptop_worker_claim(self):
        self.studio.require_approvals(self.report_id, ["money"])
        build_id = self.queued_build(model="codex")
        self.assertEqual(self.dispatched, [])
        with mock.patch.object(self.builds, "drain"):
            claimed = self.builds.codex_checkin({"worker_id": "test", "dieter_repo": True, "on_pc": True})
        self.assertIsNone(claimed)
        self.assertEqual(self.builds._row(build_id)["status"], "queued")


if __name__ == "__main__":
    unittest.main()
