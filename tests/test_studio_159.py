"""Claude Duet lane isolation and recovery (Studio #159)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import connector, routes
from apps.issues.store import StudioStore
from core.chat.builds import Builds, build_label
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


def record_current_duet_credit(db):
    now = time.time()
    UsageMonitor(db).record_snapshot(1, {
        "provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
        "usage_kind": "credit_spend", "product_pool": "Claude Duet credit", "period_kind": "credits",
        "spend_amount": 2, "currency": "USD", "availability": "current", "observed_at": now,
        "reset_at": now + 86400})


class DuetLaneReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "duet.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.sent = []
        self.routes_state = dict(routes._state)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append)
        self.studio = StudioStore(self.db)
        # Duet only takes new work while its credit reading is current (Studio #172).
        record_current_duet_credit(self.db)
        routes.configure(self.db, lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.env.stop()
        routes._state.clear()
        routes._state.update(self.routes_state)
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Duet work', 'Test', 1)")
        self.db._commit()
        return cur.lastrowid

    def test_studio_159_duet_assignment_is_durable_and_visible(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        shaped = self.studio.report(report)
        self.assertEqual((shaped["builder_lane"], shaped["builder_lane_label"]),
                         ("claude_duet", "Claude Duet"))
        self.assertEqual(StudioStore(self.db).builder_lane(report), "claude_duet")

    def test_studio_159_claude_and_codex_skip_duet_reserved_report(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        build = self.builds.start(self.chats.create("Duet work")["id"], "work", report_id=report)

        stored = self.builds._row(build["id"])
        self.assertEqual((stored["status"], stored["builder_lane"]), ("queued", "claude_duet"))
        self.assertEqual(self.sent, [])
        with mock.patch.object(self.builds, "_duet_credit_until", return_value=time.time() + 86400):
            self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        self.builds.drain(1)
        self.assertEqual(self.builds._row(build["id"])["status"], "queued")
        self.assertEqual(self.sent, [])

    def test_studio_159_duet_claim_is_single_winner_and_renewable(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        build = self.builds.start(self.chats.create("Duet work")["id"], "work", report_id=report)

        first = self.builds.duet_claim("worker-a")
        retry = self.builds.duet_claim("worker-a")
        self.assertEqual(first["id"], build["id"])
        self.assertEqual(retry["id"], build["id"])
        self.assertEqual(first["lease_token"], retry["lease_token"])
        before = retry["lease_until"]
        self.assertTrue(self.builds.duet_renew(build["id"], first["lease_token"], "worker-a", "Running tests"))
        self.assertGreaterEqual(self.builds._row(build["id"])["lease_until"], before)
        self.assertFalse(self.builds.duet_renew(build["id"], "wrong", "worker-a"))

    def test_studio_159_duet_claim_obeys_approval_and_file_claim_gates(self):
        approval_report = self.report()
        self.studio.set_builder_lane(approval_report, "claude_duet")
        approval_build = self.builds.start(self.chats.create("Approval blocked")["id"], "work",
                                           report_id=approval_report)
        self.db.connect().execute(
            "INSERT INTO studio_approval_requirements "
            "(report_id, approval_class, state) VALUES (?, 'looks', 'pending')", (approval_report,))
        self.db._commit()

        holder = self.builds.start(self.chats.create("Holder")["id"], "work")
        self.builds.update(holder["id"], status="working")
        self.builds.declare_claims(holder["id"], ["core/chat/"])
        claim_report = self.report()
        self.studio.set_builder_lane(claim_report, "claude_duet")
        claim_build = self.builds.start(self.chats.create("Claim blocked")["id"], "work",
                                        report_id=claim_report)
        self.builds.claims.add(claim_build["id"], ["core/chat/builds.py"])

        self.assertIsNone(self.builds.duet_claim("worker-a"))
        self.assertEqual(self.builds._row(approval_build["id"])["status"], "queued")
        self.assertEqual(self.builds._row(claim_build["id"])["status"], "queued")

    def test_studio_159_expired_lease_recovers_but_reassignment_removes_it(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        build = self.builds.start(self.chats.create("Recover")["id"], "work", report_id=report)
        first = self.builds.duet_claim("worker-a")
        self.builds._set(build["id"], lease_until=0)
        recovered = self.builds.duet_claim("worker-a")
        self.assertEqual(recovered["id"], first["id"])
        self.assertNotEqual(recovered["lease_token"], first["lease_token"])

        self.builds._set(build["id"], status="queued", lease_token="", lease_until=0)
        self.studio.set_builder_lane(report, "")
        self.assertIsNone(self.builds.duet_claim("worker-a"))

    def test_studio_159_completion_retry_is_idempotent(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        build = self.builds.start(self.chats.create("Complete")["id"], "work", report_id=report)
        lease = self.builds.duet_claim("worker-a")
        self.builds._set(build["id"], status="replied", lease_until=0)
        with mock.patch.object(connector, "_admin"), \
                mock.patch.object(connector, "_duet_builds", return_value=self.builds):
            result = connector.duet_complete({"build_id": build["id"], "lease_token": lease["lease_token"],
                                               "worker_id": "worker-a",
                                               "result": {"reply": "done"}})
        self.assertEqual(result, {"completed": True, "status": "replied"})

    def test_studio_159_duet_routine_keeps_safety_workflows_on_hold(self):
        routine = (Path(__file__).parents[1] / "docs" / "claude_duet_routine.md").read_text(encoding="utf-8")
        self.assertIn("Never merge a held pull request", routine)
        for workflow in ("deploy", "undo", "automerge"):
            self.assertIn(workflow, routine)

    def test_studio_159_duet_release_preserves_assignment_and_ends_attempt(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        build = self.builds.start(self.chats.create("Duet work")["id"], "work", report_id=report)
        lease = self.builds.duet_claim("worker-a")

        self.assertTrue(self.builds.duet_release(build["id"], lease["lease_token"], "worker-a",
                                                 "Missing repository access"))
        self.assertEqual(self.builds._row(build["id"])["status"], "failed")
        self.assertEqual(self.studio.builder_lane(report), "claude_duet")

    def test_studio_159_builder_label_and_lease_are_visible(self):
        report = self.report()
        self.studio.set_builder_lane(report, "claude_duet")
        chat = self.chats.create("Duet work")
        build = self.builds.start(chat["id"], "work", report_id=report)
        claimed = self.builds.duet_claim("worker-a")

        latest = self.builds.latest(chat["id"])
        self.assertEqual(build_label(latest), "Claude Duet is working on it")
        self.assertEqual(latest["builder_lane"], "claude_duet")
        self.assertTrue(latest["lease_active"])
        self.assertEqual(claimed["id"], build["id"])

    def test_studio_159_report_control_assigns_and_releases_duet(self):
        report = self.report()
        state = {"missing": [], "startable": True, "blocked_by": [], "pending_approval": [],
                 "chat_id": None, "build": None}
        with mock.patch.object(routes, "claude_state", return_value=state):
            assigned = self.client.post(f"/apps/issues/{report}/lane", data={"lane": "claude_duet"})
        self.assertEqual(assigned.status_code, 200)
        page = assigned.text
        self.assertIn("Reserved for Claude Duet", page)
        self.assertEqual(self.studio.builder_lane(report), "claude_duet")

        with mock.patch.object(routes, "claude_state", return_value=state):
            released = self.client.post(f"/apps/issues/{report}/lane", data={"lane": ""})
        self.assertEqual(released.status_code, 200)
        self.assertEqual(self.studio.builder_lane(report), "")


if __name__ == "__main__":
    unittest.main()
