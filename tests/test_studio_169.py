"""Hourly Duet reservation without blocking ordinary work (Studio #169)."""

import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import lanes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class Studio169DuetReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "duet-hourly.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda _build: None, pr_state=lambda _work: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title, area):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title,raw_feedback,user_id,area) VALUES (?,'Test',1,?)",
            (title, area))
        self.db._commit()
        return {"id": cur.lastrowid, "area": area}

    def credit(self, reset_at=None):
        now = time.time()
        return UsageMonitor(self.db).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "connector_agent", "product": lanes.CLAUDE_DUET,
            "usage_kind": "credit_spend", "product_pool": "Claude Duet credit", "period_kind": "credits",
            "spend_amount": 2, "currency": "USD", "availability": "current", "observed_at": now,
            "reset_at": reset_at or now + 86400})

    def pick(self, reports):
        def start(report_id):
            report = next(item for item in reports if item["id"] == report_id)
            row = self.builds.start(self.chats.create("Work")["id"], "work", report_id=report_id,
                                    area=report["area"], idle=True)
            return row["status"] in {"queued", "starting", "working"}
        return self.builds.idle_pick(1, reports, start, [], lambda *_args: False)

    def test_studio_169_deadline_tracks_next_utc_wake_with_five_minute_grace(self):
        before = datetime(2026, 12, 12, 1, 32, tzinfo=timezone.utc).timestamp()
        after = datetime(2026, 12, 12, 1, 34, tzinfo=timezone.utc).timestamp()

        self.assertEqual(self.builds.duet_reservation_deadline(before),
                         datetime(2026, 12, 12, 1, 38, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.builds.duet_reservation_deadline(after),
                         datetime(2026, 12, 12, 2, 38, tzinfo=timezone.utc).timestamp())
        self.assertLessEqual(self.builds.duet_reservation_deadline(after) - after, 65 * 60)

    def test_studio_169_duet_reservation_does_not_make_codex_busy(self):
        self.credit()
        self.assertIsNone(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True, "on_pc": True}))
        reports = [self.report("Duet", "Assistant"), self.report("Claude", "Trainer"),
                   self.report("Codex", "Kitchen")]

        # Studio #217: every independent eligible provider may take one item.
        self.assertEqual(self.pick(reports), 3)  # Duet, Codex and Claude are independent providers.
        duet, claude, codex = [self.builds._latest_for("report_id", item["id"]) for item in reports]
        self.assertEqual((duet["status"], duet["model"], duet["builder_lane"]),
                         ("queued", lanes.CLAUDE_DUET, lanes.CLAUDE_DUET))
        self.assertGreater(duet["duet_reserved_until"], time.time())
        self.assertEqual((claude["status"], claude["model"], claude["builder_lane"]),
                         ("starting", "claude", "claude"))
        self.assertEqual((codex["status"], codex["model"], codex["builder_lane"]),
                         ("queued", lanes.CODEX, lanes.CODEX))

    def test_studio_169_deadline_and_short_credit_fall_back_atomically(self):
        self.credit()
        report = self.report("Reserved", "Assistant")
        self.assertEqual(self.pick([report]), 1)
        build = self.builds._latest_for("report_id", report["id"])
        self.builds._conn().execute("UPDATE dieter_chat_builds SET duet_reserved_until=? WHERE id=?",
                                    (time.time() - 1, build["id"]))
        self.db._commit()

        self.assertEqual(self.builds.recover_duet(1), [build["id"]])
        recovered = self.builds._row(build["id"])
        self.assertEqual(recovered["model"], recovered["builder_lane"])
        self.assertNotEqual(recovered["builder_lane"], lanes.CLAUDE_DUET)
        self.assertEqual(recovered["duet_reserved_until"], 0)

        self.builds._set(build["id"], status="replied")
        self.credit(reset_at=self.builds.duet_reservation_deadline() - 1)
        self.assertFalse(self.builds.duet_room(1))


if __name__ == "__main__":
    unittest.main()
