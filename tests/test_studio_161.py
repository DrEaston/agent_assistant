"""Duet worker isolation and safe queued reassignment (Studio #161)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import connector
from apps.issues.store import StudioStore
from core.chat.builds import Builds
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


class Studio161DuetIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "duet-workers.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda _build: None)
        self.studio = StudioStore(self.db)
        # Duet only takes new work while its credit reading is current (Studio #172).
        record_current_duet_credit(self.db)

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def queued(self, title):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES (?, 'Test', 1)", (title,))
        self.db._commit()
        report_id = cur.lastrowid
        self.studio.set_builder_lane(report_id, "claude_duet")
        return report_id, self.builds.start(self.chats.create(title)["id"], "work", report_id=report_id)

    def test_studio_161_distinct_workers_claim_distinct_jobs_and_retry_their_own(self):
        _, first_build = self.queued("First")
        _, second_build = self.queued("Second")

        first = self.builds.duet_claim("worker-a")
        second = self.builds.duet_claim("worker-b")
        retry = self.builds.duet_claim("worker-a")

        self.assertEqual(first["id"], first_build["id"])
        self.assertEqual(second["id"], second_build["id"])
        self.assertEqual(retry["lease_token"], first["lease_token"])
        self.assertNotEqual(first["id"], second["id"])

    def test_studio_161_renewal_and_completion_are_fenced_to_worker_and_attempt(self):
        _, build = self.queued("Fenced")
        lease = self.builds.duet_claim("worker-a")

        self.assertFalse(self.builds.duet_renew(build["id"], lease["lease_token"], "worker-b"))
        self.assertFalse(self.builds.duet_renew(build["id"], "old-attempt", "worker-a"))
        with mock.patch.object(connector, "_admin"), \
                mock.patch.object(connector, "_duet_builds", return_value=self.builds):
            with self.assertRaises(connector.ToolError):
                connector.duet_complete({"build_id": build["id"], "lease_token": lease["lease_token"],
                                         "worker_id": "worker-b", "result": {"reply": "wrong worker"}})

    def test_studio_161_queued_reassignment_updates_report_and_attempt_together(self):
        report, build = self.queued("Reassign")

        self.studio.set_builder_lane(report, "")

        self.assertEqual(self.studio.builder_lane(report), "")
        self.assertEqual(self.builds._row(build["id"])["builder_lane"], "")
        self.assertIsNone(self.builds.duet_claim("worker-a"))


if __name__ == "__main__":
    unittest.main()
