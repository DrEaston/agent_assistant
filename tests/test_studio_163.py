"""Automatic, parallel Claude Duet dispatch and fallback (Studio #163)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import lanes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class Studio163AutomaticDuetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "duet-dispatch.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.chats = ChatStore(self.db)
        self.sent = []
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda _work: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title, area="Assistant", requirements=()):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title,raw_feedback,user_id,area) VALUES (?,'Test',1,?)",
            (title, area))
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, list(requirements))
        return {"id": cur.lastrowid, "area": area}

    def current_credit(self, availability="current", observed_at=None, reset_at=None):
        now = time.time()
        payload = {"provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
                   "usage_kind": "credit_spend", "product_pool": "Claude Duet credit",
                   "period_kind": "credits", "spend_amount": 2, "currency": "USD",
                   "availability": availability, "observed_at": observed_at or now,
                   "reset_at": reset_at or now + 86400}
        if availability == "unavailable":
            payload.update(unavailable_reason="credit unavailable", spend_amount=None, currency=None)
        return UsageMonitor(self.db).record_snapshot(1, payload)

    def pick(self, reports):
        def start_report(report_id):
            report = next(row for row in reports if row["id"] == report_id)
            build = self.builds.start(self.chats.create("Work")["id"], "work", report_id=report_id,
                                      area=report["area"], idle=True)
            return build["status"] in {"queued", "starting", "working"}

        return self.builds.idle_pick(1, reports, start_report, [], lambda *_args: False)

    def test_studio_163_current_credit_assigns_one_duet_job_and_keeps_claude_running(self):
        self.current_credit()
        reports = [self.report("Duet", "Assistant"), self.report("Claude", "Trainer")]

        self.assertEqual(self.pick(reports), 2)

        rows = [self.builds._latest_for("report_id", report["id"]) for report in reports]
        self.assertEqual((rows[0]["status"], rows[0]["builder_lane"]), ("queued", lanes.CLAUDE_DUET))
        self.assertEqual((rows[1]["status"], rows[1]["builder_lane"]), ("starting", lanes.CLAUDE))
        self.assertEqual(self.sent, [rows[1]["id"]])
        self.assertFalse(self.builds.duet_room(1))

    def test_studio_163_missing_stale_or_unavailable_credit_never_assigns_duet(self):
        report = self.report("Ordinary")
        self.assertEqual(self.pick([report]), 1)
        self.assertNotEqual(self.builds._latest_for("report_id", report["id"])["builder_lane"], lanes.CLAUDE_DUET)

        self.builds._set(self.builds._latest_for("report_id", report["id"])["id"], status="replied")
        self.current_credit(observed_at=time.time() - 2 * 86400)
        self.assertFalse(self.builds.duet_available(1))
        self.current_credit(availability="unavailable")
        self.assertFalse(self.builds.duet_available(1))

    def test_studio_163_area_and_file_claim_guards_still_serialize_duet(self):
        self.current_credit()
        running_report = self.report("Running", "Assistant")
        running = self.builds.start(self.chats.create("Running")["id"], "work",
                                    report_id=running_report["id"], area="Assistant")
        self.builds.declare_claims(running["id"], ["core/shared.py"])
        blocked = self.report("Blocked", "Assistant")

        self.assertEqual(self.pick([blocked]), 0)
        self.assertEqual(self.studio.builder_lane(blocked["id"]), "")

        other = self.report("Other", "Trainer")
        original_start = self.builds.start
        self.builds.declare_claims(running["id"], ["core/shared.py"])
        with mock.patch.object(self.builds, "claim_blockers", return_value=[(running["id"], "core/shared.py")]):
            self.assertEqual(self.pick([other]), 0)
        self.assertEqual(self.studio.builder_lane(other["id"]), "")
        self.assertIsNotNone(original_start)

    def test_studio_163_stale_and_unavailable_duet_attempts_fall_back_atomically(self):
        self.current_credit()
        report = self.report("Fallback")
        self.assertEqual(self.pick([report]), 1)
        build = self.builds._latest_for("report_id", report["id"])
        self.builds._conn().execute("UPDATE dieter_chat_builds SET created_at=? WHERE id=?",
                                    (time.time() - self.builds.DUET_UNCLAIMED_SECONDS - 1, build["id"]))
        self.db._commit()

        self.assertEqual(self.builds.recover_duet(1), [build["id"]])
        recovered = self.builds._row(build["id"])
        self.assertEqual((recovered["status"], recovered["builder_lane"]), ("queued", lanes.CLAUDE))
        self.assertEqual(self.studio.builder_lane(report["id"]), "")

        second = self.report("Unavailable")
        self.studio.set_builder_lane(second["id"], lanes.CLAUDE_DUET)
        queued = self.builds.start(self.chats.create("Unavailable")["id"], "work", report_id=second["id"])
        self.current_credit(availability="unavailable")
        self.assertEqual(self.builds.recover_duet(1), [queued["id"]])
        self.assertEqual(self.studio.builder_lane(second["id"]), "")


if __name__ == "__main__":
    unittest.main()
