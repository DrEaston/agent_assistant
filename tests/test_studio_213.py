import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from core.chat import lanes
from database import Database, reset_current_user_id, set_current_user_id


class Studio213ResetPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "d.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=lambda _build: None, pr_state=lambda _work: "merged")
        self.b.set_setting(1, "runner_preference", "claude")
        self.b.set_setting(1, "codex_seen", time.time())

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_213_explicit_multiday_reset_and_unknown_fallback(self):
        reset = time.time() + 3 * 86400
        self.assertAlmostEqual(self.b.handoff_all(1, reset)["claude_paused_until"], reset, delta=1)
        self.b.set_setting(1, "paused_until", 0)
        fallback = self.b.handoff_all(1)["claude_paused_until"]
        self.assertAlmostEqual(fallback, time.time() + chat_builds.PAUSE_DEFAULT, delta=2)

    def test_studio_213_pause_routes_work_to_codex_but_keeps_duet_assignment(self):
        self.b.pause_for_limit(1, time.time() + 2 * 86400)
        ordinary = self.b.start(self.chats.create("ordinary")["id"], "work", report_id=21, idle=True)
        self.assertEqual(self.b._row(ordinary["id"])["model"], "codex")
        self.b._set_report_lane(22, lanes.CLAUDE_DUET)
        duet = self.b.start(self.chats.create("duet")["id"], "work", report_id=22, idle=True)
        self.assertEqual(self.b._row(duet["id"])["builder_lane"], lanes.CLAUDE_DUET)

    def test_studio_213_handoff_reuses_newest_unfinished_work_without_duplicates(self):
        chat = self.chats.create("report")["id"]
        older = self.b.start(chat, "first", report_id=31)["id"]
        self.b._set(older, status="failed")
        newest = self.b.start(chat, "next", report_id=31)["id"]
        self.b._set(newest, status="failed")
        result = self.b.handoff_all(1, time.time() + 86400)
        self.assertEqual(result["queued"], [newest])
        self.assertEqual(self.b._row(newest)["model"], "codex")
        self.assertEqual(self.b.handoff_all(1)["queued"], [])

    def test_studio_213_multiday_pause_label_includes_date(self):
        self.b.pause_for_limit(1, time.time() + 3 * 86400)
        label = self.b.always_on(1)["paused"]
        self.assertRegex(label, r"Claude paused until ~\w{3} \w{3} \d{1,2}, \d{2}:\d{2}")


if __name__ == "__main__":
    unittest.main()


class Studio213RepeatGuardTests(unittest.TestCase):
    setUp = Studio213ResetPauseTests.setUp
    tearDown = Studio213ResetPauseTests.tearDown

    def _replied(self, report_id=41, age=60):
        build = self.b.start(self.chats.create("r")["id"], "work", report_id=report_id)["id"]
        self.b._set(build, status="replied")
        self.b.remember_report_state(build)
        self.b._conn().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?", (time.time() - age, build))
        return build

    def test_studio_213_unchanged_report_is_skipped_after_a_success(self):
        self._replied()
        self.assertFalse(self.b.report_eligible(41))
        self.assertEqual(self.b.recent_success_skip(41), "recent successful build; no newer report activity")

    def test_studio_213_quiet_window_ends(self):
        self._replied(age=chat_builds.REPEAT_QUIET_SECONDS + 60)
        self.assertEqual(self.b.recent_success_skip(41), "")
        self.assertTrue(self.b.report_eligible(41))

    def test_studio_213_new_activity_or_plan_phase_releases_it(self):
        self._replied()
        with mock.patch.object(self.b, "report_state", return_value="changed"):
            self.assertTrue(self.b.report_eligible(41))
        with mock.patch.object(self.b, "plan_progress", return_value={"next_phase": "p2"}):
            self.assertTrue(self.b.report_eligible(41))

    def test_studio_213_failed_build_is_not_a_success_cooldown(self):
        build = self._replied()
        self.b._set(build, status="failed")
        self.assertEqual(self.b.recent_success_skip(41), "")
        self.assertTrue(self.b.report_eligible(41))

    def test_studio_213_start_now_is_not_blocked(self):
        self._replied()
        again = self.b.start(self.chats.create("again")["id"], "work", report_id=41)
        self.assertTrue(again["id"])
