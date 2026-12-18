"""Studio #275: timeline bars are proven execution leases, not queue or waiting time."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.chat.builds import Builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio275TimelineExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "studio-275.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(self.token))
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)

    def build(self, status="queued", created=100):
        chat = self.builds.chats.create("Synthetic timeline")
        cursor = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds "
            "(chat_id,user_id,request,status,model,builder_lane,created_at,updated_at,progress_at) "
            "VALUES (?,1,'Test',?,'codex','codex',?,?,?)",
            (chat["id"], status, created, created, created),
        )
        self.db._commit()
        return cursor.lastrowid

    def test_studio_275_queue_time_is_not_drawn_as_execution(self):
        build_id = self.build(created=100)
        row = self.builds.timeline(1, since=1, now=1000)["builds"][0]
        self.assertEqual((row["start"], row["end"], row["running"]), (100, 101, False))

    def test_studio_275_claim_and_finish_are_the_exact_bar_and_slot(self):
        build_id = self.build(created=100)
        with mock.patch("core.chat.builds.time.time", return_value=400):
            self.builds._start_execution(build_id, "codex", "curtis_laptop/slot-2", "attempt-a")
        self.builds._set(build_id, status="working", claimed_by_worker="curtis_laptop/slot-2",
                         updated_at=900, progress_at=900, lease_until=1200)
        with mock.patch("core.chat.builds.time.time", return_value=700):
            self.builds._finish_execution(build_id, "replied")
        self.builds._set(build_id, status="replied", updated_at=950)

        row = self.builds.timeline(1, since=1, now=1000)["builds"][0]
        self.assertEqual((row["start"], row["end"]), (400, 700))
        self.assertEqual(row["lane_key"], "codex:curtis_laptop:slot-2")
        self.assertFalse(row["running"])

    def test_studio_275_reclaim_closes_old_attempt_and_records_new_slot(self):
        build_id = self.build(status="working", created=100)
        self.builds._start_execution(build_id, "codex", "curtis_laptop/slot-1", "attempt-a", 200)
        self.builds._start_execution(build_id, "codex", "curtis_laptop/slot-2", "attempt-b", 300)
        rows = [dict(row) for row in self.builds._conn().execute(
            "SELECT worker_id,started_at,ended_at,outcome FROM dieter_build_executions WHERE build_id=? ORDER BY id",
            (build_id,))]
        self.assertEqual(rows[0], {"worker_id": "curtis_laptop/slot-1", "started_at": 200,
                                  "ended_at": 300, "outcome": "reclaimed"})
        self.assertEqual((rows[1]["worker_id"], rows[1]["started_at"], rows[1]["ended_at"]),
                         ("curtis_laptop/slot-2", 300, None))
        self.builds._set(build_id, claimed_by_worker="curtis_laptop/slot-2", progress_at=350, updated_at=350,
                         lease_until=500)
        bars = self.builds.timeline(1, since=1, now=350)["builds"]
        self.assertEqual([(bar["lane_key"], bar["start"], bar["end"]) for bar in bars], [
            ("codex:curtis_laptop:slot-1", 200, 300),
            ("codex:curtis_laptop:slot-2", 300, 350),
        ])


if __name__ == "__main__":
    unittest.main()
