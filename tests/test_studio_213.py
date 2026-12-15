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



class Studio213WorkerScriptsTests(unittest.TestCase):
    """Reopened Dec 13: the slot clone's working tree is never updated, so the worker ran weeks-old usage scripts
    that never sent the refresh's failure reports. It now runs main's copies."""

    def setUp(self):
        from scripts import codex_build_worker as w
        self.w = w
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        patch = mock.patch.object(w, "HOME", home)
        patch.start()
        self.addCleanup(patch.stop)
        self.clone = home / "codex-clone-slot-1"
        (self.clone / "scripts").mkdir(parents=True)
        for name in w.USAGE_SCRIPTS:
            (self.clone / "scripts" / name).write_text("# stale copy\n", encoding="utf-8")

    def runner(self, main_ok=True):
        calls = []

        def run(command, cwd, **kwargs):
            calls.append((command, cwd))
            if command[:2] == ["git", "show"]:
                name = command[2].rsplit("/", 1)[-1]
                return mock.Mock(returncode=0 if main_ok else 128, stdout=f"# main's {name}\n" if main_ok else "")
            return mock.Mock(returncode=0, stdout="")
        return run, calls

    def test_studio_213_worker_runs_mains_refresh_not_the_stale_clone_copy(self):
        run, calls = self.runner()
        self.assertEqual("ok", self.w.collect_claude_usage(run, self.clone))
        script = Path(calls[-1][0][1])
        self.assertNotEqual(self.clone / "scripts", script.parent)
        self.assertEqual("# main's refresh_claude_usage.py\n", script.read_text(encoding="utf-8"))
        # its imports sit beside it, from main too
        self.assertEqual("# main's collect_ai_usage.py\n", (script.parent / "collect_ai_usage.py").read_text())
        self.assertEqual("# main's report_ai_usage.py\n", (script.parent / "report_ai_usage.py").read_text())
        self.assertIn(["git", "fetch", "origin", "main"], [c[0] for c in calls])

    def test_studio_213_codex_reading_also_uses_mains_copy(self):
        run, calls = self.runner()
        self.assertEqual("ok", self.w.collect_usage(run, self.clone))
        self.assertEqual("# main's collect_ai_usage.py\n", Path(calls[-1][0][1]).read_text(encoding="utf-8"))
        self.assertEqual("--codex", calls[-1][0][-1])

    def test_studio_213_falls_back_to_the_clone_when_main_cant_be_read(self):
        run, calls = self.runner(main_ok=False)
        self.assertEqual("ok", self.w.collect_claude_usage(run, self.clone))
        self.assertEqual(self.clone / "scripts" / "refresh_claude_usage.py", Path(calls[-1][0][1]))

    def test_studio_213_each_slot_has_its_own_script_folder(self):
        run, _ = self.runner()
        other = Path(self.tmp.name) / "codex-clone-slot-2"
        (other / "scripts").mkdir(parents=True)
        self.assertNotEqual(self.w.usage_scripts(run, self.clone), self.w.usage_scripts(run, other))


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


class Studio213UsageFreshnessTests(unittest.TestCase):
    def setUp(self):
        from core.usage_monitor import UsageMonitor
        self.UsageMonitor = UsageMonitor
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "d.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.b = chat_builds.Builds(self.db, ChatStore(self.db), dispatch=lambda _build: None)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def reading(self, period, remaining, at, source="claude_oauth_usage"):
        self.UsageMonitor(self.db, clock=lambda: at).record_snapshot(1, {
            "provider": "anthropic", "source_kind": source, "product": "claude_code", "usage_kind": "allowance",
            "period_kind": period, "product_pool": "Claude Code", "remaining_percent": remaining,
            "reset_at": at + (4 * 3600 if period == "rolling" else 3 * 86400)})

    def test_studio_213_fresh_exhausted_rolling_blocks_without_a_weekly_reading(self):
        now = time.time()
        self.reading("rolling", 0, now)
        capacity = self.b.claude_capacity(1, now)
        self.assertFalse(capacity["allowed"])
        self.assertIn("five-hour", capacity["reason"])

    def test_studio_213_fresh_weekly_alone_and_no_reading_keep_the_fallback(self):
        now = time.time()
        self.assertTrue(self.b.claude_capacity(1, now)["allowed"])
        self.reading("weekly", 90, now)
        self.assertTrue(self.b.claude_capacity(1, now)["allowed"])

    def test_studio_213_drain_rechecks_before_each_claude_start(self):
        for i in range(3):
            self.b._conn().execute(
                "INSERT INTO dieter_chat_builds (user_id, chat_id, request, status, model, created_at, updated_at) "
                "VALUES (1, ?, 'x', 'queued', 'claude', ?, ?)", (i + 1, time.time(), time.time()))
        self.db._commit()
        calls = []
        verdicts = iter([True, True, False])
        self.b.claude_on_weekly_pace = lambda _u: calls.append(1) or next(verdicts)
        self.b._send = lambda _id: None
        self.b._hand_to_codex = lambda _u: calls.append("handed")
        self.b.drain(1)
        started = self.b._conn().execute("SELECT count(*) n FROM dieter_chat_builds WHERE status='starting'").fetchone()["n"]
        self.assertEqual(2, started)
        self.assertIn("handed", calls)

    def test_studio_213_failed_refresh_keeps_reading_and_reports_reason(self):
        now = time.time()
        self.reading("weekly", 50, now - 3 * 3600)
        monitor = self.UsageMonitor(self.db, clock=lambda: now)
        monitor.record_refresh_failure(1, "anthropic", "claude_oauth_usage", "The PC's Claude sign-in is not available.")
        status = monitor.claude_code_status(1)
        self.assertFalse(status["fresh"])
        self.assertEqual("The PC's Claude sign-in is not available.", status["reason"])
        self.assertAlmostEqual(now - 3 * 3600, status["last_reading_at"], delta=1)
        self.assertEqual(now, status["last_attempt_at"])

    def test_studio_213_status_is_fresh_under_two_hours_and_names_missing_meter(self):
        now = time.time()
        monitor = self.UsageMonitor(self.db, clock=lambda: now)
        self.assertIn("No Claude Code reading", monitor.claude_code_status(1)["reason"])
        self.reading("weekly", 50, now - 600)
        self.assertTrue(monitor.claude_code_status(1)["fresh"])

    def test_studio_213_assistant_notice_text(self):
        from apps.assistant import routes
        now = time.time()
        monitor = self.UsageMonitor(self.db, clock=lambda: now)
        self.assertIn("not current", routes._claude_code_notice(monitor, 1)["text"])
        self.reading("weekly", 50, now - 600)
        self.assertIn("current (read 10 min ago)", routes._claude_code_notice(monitor, 1)["text"])

    def test_studio_213_idle_worker_refreshes_claude_usage_on_a_cadence(self):
        from scripts import codex_build_worker as w
        w.CLAUDE_USAGE_CHECK["at"] = 0.0
        collector = mock.Mock(return_value="ok")
        self.assertEqual("ok", w.refresh_claude_usage_if_due(now=1000, collector=collector))
        self.assertIsNone(w.refresh_claude_usage_if_due(now=1100, collector=collector))
        self.assertEqual("ok", w.refresh_claude_usage_if_due(now=1000 + w.CLAUDE_USAGE_EVERY, collector=collector))
        self.assertEqual(2, collector.call_count)

    def test_studio_213_failed_refresh_is_reported_without_provider_text(self):
        import json
        from scripts import refresh_claude_usage as r
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            sent = []
            with mock.patch.object(r.reporter, "load_token", return_value="device"):
                result = r.refresh(now=100_000, state_path=state, token_loader=lambda: "tok",
                                   opener=mock.Mock(side_effect=OSError("secret provider text")),
                                   failure_sender=lambda url, tok, body: sent.append(body))
                again = r.refresh(now=100_060, state_path=state, token_loader=lambda: "tok",
                                  opener=mock.Mock(side_effect=OSError("x")),
                                  failure_sender=lambda url, tok, body: sent.append(body))
            self.assertEqual(1, result)
            self.assertEqual(0, again)  # retry backoff
            self.assertEqual(1, len(sent))
            self.assertTrue(sent[0]["refresh_failed"])
            self.assertNotIn("secret", json.dumps(sent[0]))


class Studio213CodexFirstTests(unittest.TestCase):
    """Fix 1 Curtis approved on Dec 13 ("Do both"): no automatic Claude builds. Idle picks, chained next steps and
    Start now went to a free Claude lane while both Codex slots sat idle (build 598 on #228, 12:47 PM)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "d.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.sent = []
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda _work: "merged")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def codex_up(self):
        self.b.codex_checkin({"worker_id": "pc", "dieter_repo": True})

    def test_studio_213_automatic_builds_go_to_codex_when_claude_is_free(self):
        self.codex_up()
        for n, kind in enumerate(({"idle": True}, {"chained": True}, {"studio_start": True})):
            build = self.b.start(self.chats.create(f"auto {n}")["id"], "work", report_id=40 + n, **kind)
            row = self.b._row(build["id"])
            self.assertEqual((row["status"], row["model"], row["builder_lane"]), ("queued", "codex", "codex"), kind)
        self.assertEqual(self.sent, [])  # nothing went to Claude

    def test_studio_213_codex_preference_alone_sends_a_chat_request_to_codex(self):
        self.codex_up()
        build = self.b.start(self.chats.create("chat")["id"], "work")
        self.assertEqual((build["status"], build["model"]), ("queued", "codex"))

    def test_studio_213_saved_claude_preference_keeps_a_chat_request_on_claude(self):
        self.codex_up()
        self.b.set_setting(1, "runner_preference", "claude")
        build = self.b.start(self.chats.create("chat")["id"], "work")
        self.assertEqual((build["status"], build["model"]), ("starting", "claude"))

    def test_studio_213_automatic_build_falls_back_to_claude_only_without_codex(self):
        build = self.b.start(self.chats.create("no codex")["id"], "work", report_id=50, studio_start=True)
        self.assertEqual((build["status"], build["model"]), ("starting", "claude"))

    def test_studio_213_idle_picker_only_fills_a_free_codex_slot(self):
        self.assertTrue(self.b.idle_room(1))  # no Codex worker alive: Claude stays the fallback
        self.codex_up()
        self.assertTrue(self.b.idle_room(1))
        for n in range(2):  # fill every live slot
            self.b.start(self.chats.create(f"fill {n}")["id"], "work", report_id=60 + n, idle=True)
        options = {item["provider"]: item for item in self.b.provider_options(
            {"user_id": 1, "automatic": True}, 1)}
        self.assertFalse(options["claude"]["can_run"])  # Claude stays reserved while Codex is available.
