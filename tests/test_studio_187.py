"""Independent Claude lane and allowance floor regression tests (Studio #187)."""
import os, tempfile, time, unittest
from pathlib import Path
from unittest import mock
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id

class Studio187ParallelClaudeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio187.db")); self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start(); self.addCleanup(env.stop)
        self.chats, self.sent = ChatStore(self.db), []
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append)
    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()
    def reading(self, remaining, period="weekly"):
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": period, "product_pool": "Claude Code",
            "remaining_percent": remaining, "reset_at": now + 2 * 86400})
    # #187's independent Claude lane for automatic work was replaced by Studio #213 (Curtis, Dec 13: no automatic
    # Claude builds). These two check the replacement: with Codex alive, idle and Start now work goes to Codex.
    def test_studio_187_claude_and_codex_receive_separate_parallel_work(self):
        self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True})
        idle = self.builds.start(self.chats.create("Idle")['id'], "work", idle=True)
        self.assertEqual((idle["status"], idle["model"]), ("queued", "codex"))
        self.assertEqual(self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True}), idle["id"])
        self.assertEqual(self.sent, [])
    def test_studio_187_start_now_uses_open_claude_lane_despite_codex_preference(self):
        self.builds.codex_checkin({"worker_id": "pc", "dieter_repo": True})
        self.builds.set_setting(1, "runner_preference", "codex")
        started = self.builds.start(self.chats.create("Report")['id'], "work", report_id=187, studio_start=True)
        self.assertEqual((started["status"], started["model"], started["builder_lane"]),
                         ("queued", "codex", "codex"))
        self.assertEqual(self.sent, [])
    def test_studio_187_floor_is_configurable_and_rolling_limit_stops_new_claude_work(self):
        self.builds.set_setting(1, "claude_weekly_floor", "25"); self.reading(24); self.reading(80, "rolling")
        self.assertFalse(self.builds.claude_on_weekly_pace(1))
        self.assertEqual(25, self.builds.always_on(1)["claude_weekly_floor"])
        self.reading(80); self.reading(0, "rolling")
        self.assertFalse(self.builds.claude_on_weekly_pace(1))
    def test_studio_187_stale_reading_allows_only_one_claude_build(self):
        old = time.time() - 4 * 3600
        UsageMonitor(self.db, clock=lambda: old).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 80, "reset_at": time.time() + 86400})
        first = self.builds.start(self.chats.create("First")['id'], "work")
        second = self.builds.start(self.chats.create("Second")['id'], "work")
        self.assertEqual((first["status"], first["model"]), ("starting", "claude"))
        self.assertEqual(second["status"], "queued")
        self.assertEqual(self.sent, [first["id"]])
