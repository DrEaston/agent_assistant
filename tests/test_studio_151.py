"""Unified work-conserving scheduling across Claude and Codex (Studio #151)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class MultilaneSchedulerTests(unittest.TestCase):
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
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('Synthetic', 'Test', 1)"
        )
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, list(requirements))
        return cur.lastrowid

    def start(self, report=None, rank=1):
        return self.builds.start(self.chats.create("Synthetic")['id'], "work", report_id=report, rank=rank)

    def test_studio_151_one_preference_routes_start_now_and_background_to_codex(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}))
        manual = self.start()
        background = self.builds.start(self.chats.create("Background")['id'], "work", idle=True)
        self.assertEqual(self.builds.runner_preference(1), "codex")
        # Studio #213: idle work no longer takes a free Claude lane while Codex is alive.
        self.assertEqual([(manual["status"], manual["model"]), (background["status"], background["model"])],
                         [("queued", "codex"), ("queued", "codex")])
        self.assertEqual(self.sent, [])

    def test_studio_151_independent_claude_and_codex_jobs_run_together(self):
        self.builds.set_setting(1, "runner_preference", "claude")
        self.assertIsNone(self.builds.codex_checkin(
            {"worker_id": "connector", "dieter_repo": True, "dieter_connector": True}))
        codex_only = self.start(self.report(["dieter_connector"]))
        claude = self.start(self.report())
        self.assertEqual((codex_only["status"], codex_only["model"]), ("queued", "codex"))
        self.assertEqual((claude["status"], claude["model"]), ("starting", "claude"))
        self.assertEqual(self.builds.codex_checkin(
            {"worker_id": "connector", "dieter_repo": True, "dieter_connector": True}), codex_only["id"])
        self.assertEqual(self.sent, [claude["id"]])

    def test_studio_151_workers_skip_ineligible_head_and_each_own_one_lane(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "alpha", "dieter_repo": True}))
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "beta", "dieter_repo": True}))
        blocked_head = self.start(self.report(["needs_gpu"]), rank=0)
        first = self.start(self.report(), rank=5)
        second = self.start(self.report(), rank=6)
        self.assertEqual(self.builds.codex_checkin({"worker_id": "alpha", "dieter_repo": True}), first["id"])
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "alpha", "dieter_repo": True}))
        self.assertEqual(self.builds.codex_checkin({"worker_id": "beta", "dieter_repo": True}), second["id"])
        self.assertEqual(self.builds._row(blocked_head["id"])["status"], "queued")

    def test_studio_151_same_file_conflict_serializes_but_priority_is_not_a_dependency(self):
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "alpha", "dieter_repo": True}))
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "beta", "dieter_repo": True}))
        first = self.start(self.report(), rank=1)
        self.builds.declare_claims(first["id"], ["core/shared.py"])
        self.assertEqual(self.builds.codex_checkin({"worker_id": "alpha", "dieter_repo": True}), first["id"])
        conflict = self.start(self.report(), rank=0)
        self.builds.declare_claims(conflict["id"], ["core/shared.py"])
        independent = self.start(self.report(), rank=9)
        self.builds.declare_claims(independent["id"], ["apps/assistant/independent.py"])
        self.assertEqual(self.builds.codex_checkin({"worker_id": "beta", "dieter_repo": True}), independent["id"])
        self.assertEqual(self.builds._row(conflict["id"])["status"], "queued")


if __name__ == "__main__":
    unittest.main()
