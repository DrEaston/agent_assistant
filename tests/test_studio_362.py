"""Studio #362: named Duet claims and review-only timeline entries."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.chat import lanes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio362DuetTimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-362.db"))
        self.db.init()
        self.previous_user = set_current_user_id(1)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)

    def tearDown(self):
        reset_current_user_id(self.previous_user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title="Named Duet work"):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title,raw_feedback,user_id,area,status) "
            "VALUES (?, 'Details', 1, 'Build system', 'open')", (title,))
        self.db._commit()
        return cur.lastrowid

    def queued(self, report_id, lane=lanes.CODEX):
        chat = self.chats.create(f"Studio #{report_id}")
        build = self.builds.start(chat["id"], "work", report_id=report_id, area="Build system")
        self.builds._set(build["id"], status="queued", model=lane, builder_lane=lane)
        return self.builds._row(build["id"])

    def test_named_claim_takes_that_open_report_from_an_unclaimed_queue(self):
        wanted = self.report("Wanted")
        other = self.report("Other")
        wanted_build = self.queued(wanted)
        self.queued(other, lanes.CLAUDE_DUET)

        with mock.patch.object(self.builds, "duet_available", return_value=True):
            claimed = self.builds.duet_claim("duet-reviewer", "claude", wanted)

        self.assertEqual(wanted_build["id"], claimed["id"])
        self.assertEqual((lanes.CLAUDE_DUET, "duet-reviewer"),
                         (claimed["builder_lane"], claimed["claimed_by_worker"]))

    def test_named_claim_refuses_report_with_colliding_active_work(self):
        report_id = self.report()
        active = self.queued(report_id)
        self.builds._set(active["id"], status="working", claimed_by_worker="codex/slot-1",
                         lease_token="active", lease_until=10**12)

        with mock.patch.object(self.builds, "duet_available", return_value=True):
            self.assertIsNone(self.builds.duet_claim("duet-reviewer", report_id=report_id))

    def test_review_only_work_is_a_completed_duet_timeline_bar(self):
        report_id = self.report("Security review")
        chat = self.chats.create(f"Studio #{report_id}: review-only work")

        recorded = self.builds.record_duet_review(
            chat["id"], report_id, "duet-reviewer", "Reviewed current head; no blockers.",
            1_798_000_000, 1_798_001_500, "claude")
        bar = next(item for item in self.builds.timeline(1, since=1_797_999_000, now=1_798_002_000)["builds"]
                   if item["build_id"] == recorded["id"])

        self.assertEqual(("claude_duet", 1_798_000_000, 1_798_001_500, "checked"),
                         (bar["lane_key"], bar["start"], bar["end"], bar["outcome"]))
        self.assertEqual(report_id, bar["report_id"])

    def test_named_claim_does_not_return_workers_different_active_report(self):
        first = self.report("First")
        second = self.report("Second")
        first_build = self.queued(first, lanes.CLAUDE_DUET)
        self.queued(second, lanes.CLAUDE_DUET)
        self.builds._set(first_build["id"], status="working", claimed_by_worker="same-worker",
                         lease_token="first", lease_until=10**12)

        with mock.patch.object(self.builds, "duet_available", return_value=True):
            self.assertIsNone(self.builds.duet_claim("same-worker", report_id=second))


if __name__ == "__main__":
    unittest.main()
