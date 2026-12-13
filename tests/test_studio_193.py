"""Adaptive Claude and Codex reserves (Studio #193)."""
import os, tempfile, time, unittest
from pathlib import Path
from unittest import mock
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id

class AdaptiveReserveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "reserve.db")); self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start(); self.addCleanup(env.stop)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda _: None)
    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()
    def reading(self, period, remaining, now, reset, provider="anthropic", product="claude_code", pool="Claude Code"):
        UsageMonitor(self.db, clock=lambda: now).record_snapshot(1, {
            "provider": provider, "source_kind": "claude_statusline" if provider == "anthropic" else "codex_session_log",
            "product": product, "usage_kind": "allowance", "period_kind": period, "product_pool": pool,
            "remaining_percent": remaining, "reset_at": reset})
    def test_studio_193_minimum_and_final_day_taper_release_allowance(self):
        now = time.time(); self.builds.set_claude_minimum_reserve(1, 20)
        self.reading("weekly", 18, now, now + 2 * 86400); self.reading("rolling", 90, now, now + 4 * 3600)
        early = self.builds.claude_capacity(1, now)
        self.assertFalse(early["allowed"]); self.assertEqual(early["effective_reserve"], 18)
        late_now = now + 1.5 * 86400
        self.reading("weekly", 18, late_now, now + 2 * 86400)
        self.reading("rolling", 90, late_now, late_now + 4 * 3600)
        late = self.builds.claude_capacity(1, late_now)
        self.assertTrue(late["allowed"]); self.assertAlmostEqual(late["effective_reserve"], 9, places=1)
    def test_studio_193_five_hour_room_blocks_a_typical_build(self):
        now = time.time(); self.reading("weekly", 80, now, now + 3 * 86400)
        self.reading("rolling", 19, now, now + 4 * 3600)
        capacity = self.builds.claude_capacity(1, now)
        self.assertFalse(capacity["allowed"]); self.assertIn("five-hour", capacity["reason"])
    def test_studio_193_stale_readings_keep_one_build_fallback(self):
        now = time.time(); old = now - 3 * 3600
        self.reading("weekly", 80, old, now + 3 * 86400); self.reading("rolling", 80, old, now + 2 * 3600)
        self.assertTrue(self.builds.claude_capacity(1, now)["allowed"])
        build = self.builds.start(self.builds.chats.create("One")["id"], "work")
        self.assertEqual(build["status"], "starting")
        self.assertFalse(self.builds.claude_capacity(1, now)["allowed"])
    def test_studio_193_codex_slot_modes_use_fresh_reading_and_tapered_reserve(self):
        now = time.time(); reset = now + 5 * 86400
        self.reading("weekly", 20, now, reset, "openai", "shared_agent_pool", "Codex shared pool")
        self.builds.set_codex_allowance_policy(1, "reserve", 15)
        self.assertTrue(self.builds.codex_allowance_summary(1, now)["allowed"])
        self.builds.set_codex_allowance_policy(1, "strict_pace", 15)
        self.assertFalse(self.builds.codex_allowance_summary(1, now)["allowed"])
        self.builds.set_codex_allowance_policy(1, "always_on", 15)
        self.assertTrue(self.builds.codex_allowance_summary(1, now)["allowed"])

if __name__ == "__main__": unittest.main()
