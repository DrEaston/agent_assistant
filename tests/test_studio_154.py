"""Unified runner eligibility and atomic reservation (Studio #154)."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class UnifiedReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "scheduler.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.sent = []
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda work: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, requirements=()):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)")
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, list(requirements))
        return cur.lastrowid

    def start(self, report=None):
        return self.builds.start(self.chats.create("Synthetic")["id"], "work", report_id=report)

    def test_studio_154_exhausted_codex_falls_back_to_eligible_claude(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        self.builds.set_setting(1, "runner_preference", "codex")
        self.builds.pause_codex(1)
        build = self.start()
        self.assertEqual((build["status"], build["model"]), ("starting", "claude"))
        self.assertEqual(self.sent, [build["id"]])

    def test_studio_154_exhausted_claude_falls_back_to_eligible_codex(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        self.builds.set_setting(1, "runner_preference", "claude")
        self.builds.set_setting(1, "paused_until", str(__import__("time").time() + 3600))
        build = self.start()
        self.assertEqual((build["status"], build["model"]), ("queued", "codex"))

    def test_studio_154_simultaneous_checkins_reserve_a_job_at_most_once(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "seed", "dieter_repo": True}))
        build = self.start()
        barrier = threading.Barrier(2, timeout=1)
        original = self.builds._reserve_codex_build

        def reserve(*args):
            try:  # unlocked, both threads meet here and race; with Studio #180's lock the second waits its turn
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            return original(*args)

        results = []

        def check(worker):
            token = set_current_user_id(1)
            try:
                results.append(self.builds.codex_checkin({"worker_id": worker, "dieter_repo": True}))
            finally:
                reset_current_user_id(token)

        with mock.patch.object(self.builds, "_reserve_codex_build", side_effect=reserve):
            threads = [threading.Thread(target=check, args=(worker,), daemon=True) for worker in ("alpha", "beta")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(results.count(build["id"]), 1)
        self.assertEqual(results.count(None), 1)

    def test_studio_154_reservation_rechecks_claim_approval_and_capability_gates(self):
        self.assertIsNone(self.builds.codex_checkin(
            {"worker_id": "connector", "dieter_repo": True, "dieter_connector": True}))
        first = self.start(self.report())
        self.builds.declare_claims(first["id"], ["core/shared.py"])
        self.assertEqual(self.builds.codex_checkin({"worker_id": "first", "dieter_repo": True}), first["id"])

        conflict = self.start(self.report())
        self.builds.declare_claims(conflict["id"], ["core/shared.py"])
        approval_report = self.report()
        self.studio.require_approvals(approval_report, ["money"])
        approval_wait = self.start(approval_report)
        capable_only = self.start(self.report(["dieter_connector"]))
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "plain", "dieter_repo": True}))
        self.assertEqual(self.builds._row(conflict["id"])["status"], "queued")
        self.assertEqual(self.builds._row(approval_wait["id"])["status"], "queued")
        self.assertEqual(self.builds.codex_checkin(
            {"worker_id": "connector-2", "dieter_repo": True, "dieter_connector": True}), capable_only["id"])


if __name__ == "__main__":
    unittest.main()
