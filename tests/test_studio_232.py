import tempfile
import time
import unittest
from pathlib import Path

from core.chat.builds import Builds, LEASE_LOST
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class Studio232TimelineSlotsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "studio-232.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(self.token))
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)

    def _build(self, worker_id, *, start=None, confirmed=None):
        chat = self.chats.create("Timeline slot test")
        now = time.time()
        start = start or now - 60
        confirmed = confirmed or now
        cursor = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds "
            "(chat_id,user_id,request,status,model,builder_lane,claimed_by_worker,created_at,updated_at,progress_at) "
            "VALUES (?,1,'Test','working','codex','codex',?,?,?,?)",
            (chat["id"], worker_id, start, confirmed, confirmed),
        )
        self.db._commit()
        return cursor.lastrowid

    def test_studio_232_codex_builds_use_actual_machine_and_slot_rows(self):
        first = self._build("workstation/slot-1")
        second = self._build("workstation/slot-2")
        other_machine = self._build("laptop/slot-1")

        rows = {row["id"]: row for row in self.builds.timeline(1)["builds"]}

        self.assertEqual(rows[first]["lane_key"], "codex:workstation:slot-1")
        self.assertEqual(rows[second]["lane_key"], "codex:workstation:slot-2")
        self.assertEqual(rows[other_machine]["lane_key"], "codex:laptop:slot-1")
        self.assertEqual(rows[second]["lane_name"], "Codex · workstation · slot 2")

    def test_studio_232_old_codex_builds_have_an_unknown_slot_row(self):
        old = self._build("")
        legacy = self._build("legacy-worker")

        rows = {row["id"]: row for row in self.builds.timeline(1)["builds"]}

        for build_id in (old, legacy):
            self.assertEqual(rows[build_id]["lane_key"], "codex")
            self.assertEqual(rows[build_id]["lane_name"], "Codex (slot unknown)")

    def test_studio_232_legacy_rows_are_markers_not_unproven_work_bars(self):
        start = time.time() - 300
        confirmed = start + 90
        build_id = self._build("workstation/slot-1", start=start, confirmed=confirmed)

        row = {row["id"]: row for row in self.builds.timeline(1, now=start + 300)["builds"]}[build_id]

        self.assertEqual(row["start"], confirmed)
        self.assertEqual(row["end"], confirmed + 1)

    def test_studio_232_legacy_expired_lease_does_not_invent_an_execution_start(self):
        start = time.time() - 300
        build_id = self._build("workstation/slot-1", start=start, confirmed=start + 240)
        self.builds._set(build_id, status="stopped", outcome=LEASE_LOST,
                         lease_until=start + 120, updated_at=start + 240, progress_at=start + 240)

        row = {row["id"]: row for row in self.builds.timeline(1)["builds"]}[build_id]

        self.assertEqual((row["start"], row["end"]), (start + 240, start + 241))

    def test_studio_232_mobile_timeline_keeps_short_default_range(self):
        script = Path("core/ui/static/dieter-timeline.js").read_text(encoding="utf-8")
        self.assertIn('matchMedia("(max-width: 600px)").matches ? 6 : 24', script)
        self.assertIn('lane.key.startsWith("codex")', script)


if __name__ == "__main__":
    unittest.main()
