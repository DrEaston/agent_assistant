"""The Codex lane: while Claude is paused, a worker on his PC builds one at a time (Studio #72, step 2)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id
from apps.assistant.board import Board
from apps.assistant.repos import Repos
from core.usage_monitor import UsageMonitor


class CodexLaneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.dispatched = []
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append, pr_state=lambda w: "open")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def alive(self):
        self.assertIsNone(self.b.codex_checkin())  # the worker checks in (nothing waiting yet)

    def queue(self, name):
        return self.b.start(self.chats.create(name)["id"], "work")["id"]

    def test_studio_072_paused_claude_hands_builds_to_codex_one_at_a_time(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        first, second = self.queue("a"), self.queue("b")
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.b.codex_checkin(), first)
        row = self.b._row(first)
        self.assertEqual((row["model"], row["status"]), ("codex", "starting"))
        self.assertIsNone(self.b.codex_checkin())  # one at a time
        self.b.update(first, reply="Done.")
        self.assertIn("(Built by Codex.)", self.chats.messages(row["chat_id"])[-1]["text"])
        self.assertEqual(self.b.codex_checkin(), second)
        self.assertEqual(self.dispatched, [])  # the workflow never started

    def test_the_build_that_hits_claudes_limit_is_requeued_for_codex(self):
        self.alive()
        self.b.set_setting(1, "runner_preference", "claude")
        build = self.queue("a")
        self.assertEqual(self.dispatched, [build])

        self.b.update(build, status="failed", reply="Claude's plan limit was reached.", plan_limit=True,
                      limit_reset=time.time() + 7200)

        row = self.b._row(build)
        self.assertEqual((row["status"], row["model"], row["plan_limit"]), ("queued", "codex", 1))
        self.assertEqual(self.b.codex_checkin(), build)

    def test_a_claude_limit_build_waits_queued_until_the_worker_checks_in(self):
        build = self.queue("a")
        self.b.update(build, status="failed", reply="Claude's plan limit was reached.", plan_limit=True,
                      limit_reset=time.time() + 7200)

        self.assertEqual(self.b._row(build)["status"], "queued")
        self.assertEqual(self.b.codex_checkin(), build)

    def test_a_project_in_another_repo_goes_to_codex_with_its_repo(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        chat = self.chats.create("p")["id"]
        number = self.b._queue_project(1, chat, "work", 13, repo="Owner/lab").lastrowid
        self.b.drain(1)
        self.assertEqual(self.b.codex_work(), {"build": number, "repo": "Owner/lab", "slots_setting": 1})
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.b.codex_work(), {"build": None, "repo": "", "slots_setting": 1})

    def test_the_picker_no_longer_skips_repo_projects_while_claude_is_paused(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        started = []
        def start_project(pid, name, note):
            started.append(pid)
            return self.b.start_idle_project(pid, name, note, repo="Owner/lab") == "queued"
        self.b.idle_pick(1, [], lambda r: False, [{"id": 13, "name": "Viewer", "repo": "Owner/lab"}], start_project)
        self.assertEqual(started, [13])

    def test_no_worker_means_builds_wait(self):
        self.b.pause_for_limit(1, time.time() + 7200)
        build = self.b.start(self.chats.create("a")["id"], "work", report_id=5)["id"]
        self.assertEqual(self.b._row(build)["status"], "queued")
        self.assertIsNone(self.b._row(build)["model"] if self.b._row(build)["model"] != "claude" else None)
        self.assertIn("Paused: Claude plan limit", self.b.always_on(1)["paused"])
        self.assertNotIn("Codex is building", self.b.always_on(1)["paused"])

    def test_confirmed_limit_requeues_a_generic_failure(self):
        build = self.queue("a")
        self.b.update(build, status="failed", reply="Generic Claude error")
        with self.assertRaises(ValueError):
            self.b.handoff_after_limit(2, build)
        result = self.b.handoff_after_limit(1, build)
        self.assertEqual(result["status"], "queued")
        self.assertTrue(result["claude_paused_until"])
        later = self.queue("b")
        self.assertEqual(self.dispatched, [build])
        self.assertEqual(self.b._row(later)["status"], "queued")
        self.assertEqual(self.b.codex_checkin(), build)

    def test_studio_086_start_now_uses_claude_and_background_uses_codex(self):
        self.b.set_setting(1, "codex_seen", time.time())
        self.assertIsNone(self.b.codex_checkin())
        self.assertEqual(len(self.dispatched), 0)
        manual = self.queue("a")
        self.assertEqual((self.b._row(manual)["status"], self.b._row(manual)["model"]), ("queued", "codex"))
        background = self.b.start(self.chats.create("background")["id"], "work", report_id=5, idle=True)
        # Studio #213: automatic work goes to Codex too while a Codex worker is alive (no automatic Claude builds).
        self.assertEqual((background["status"], background["model"]), ("queued", "codex"))
        self.assertEqual(self.b.codex_checkin(), manual)

    def test_background_falls_back_to_claude_when_codex_is_offline_or_paused(self):
        offline = self.b.start(self.chats.create("offline")["id"], "work", report_id=5, idle=True)
        self.assertEqual((offline["status"], offline["model"]), ("starting", "claude"))
        self.b.set_setting(1, "codex_seen", time.time())
        self.b.set_setting(1, "codex_paused_until", time.time() + 3600)
        paused = self.b.start(self.chats.create("paused")["id"], "work", report_id=6, idle=True)
        self.assertEqual((paused["status"], paused["model"]), ("starting", "claude"))

    def test_studio_110_claude_waits_when_weekly_usage_is_ahead(self):
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 10, "reset_at": now + 4 * 86400,
        })
        build = self.b.start(self.chats.create("paced")["id"], "work")
        self.assertEqual((build["status"], build["model"]), ("queued", "claude"))
        self.assertIn("weekly floor", build["say"])
        self.assertFalse(self.b.idle_room(1))
        self.assertIn("weekly floor", self.b.always_on(1)["paused"])

    def test_paced_claude_hands_queued_work_to_codex(self):
        """Dec 9: three builds sat queued for Claude's weekly pace while Codex was idle."""
        self.alive()
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 10, "reset_at": now + 4 * 86400,
        })
        build = self.b.start(self.chats.create("paced")["id"], "work")
        self.assertEqual(build["status"], "queued")
        self.assertIn("weekly floor", build["say"])
        self.b.drain(1)
        self.assertEqual(self.b.codex_checkin(), build["id"])

    def test_claude_runs_when_weekly_usage_is_on_pace(self):
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 80, "reset_at": now + 4 * 86400,
        })
        build = self.b.start(self.chats.create("paced")["id"], "work")
        self.assertEqual((build["status"], build["model"]), ("starting", "claude"))

    def test_missing_or_stale_weekly_usage_does_not_block_claude(self):
        self.assertTrue(self.b.claude_on_weekly_pace(1))
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now - 2 * 86400).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "claude_statusline", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 1, "reset_at": now + 4 * 86400,
        })
        self.assertTrue(self.b.claude_on_weekly_pace(1))

    def test_studio_112_old_manual_reading_allows_one_claude_build(self):
        now = time.time()
        UsageMonitor(self.db, clock=lambda: now - 7 * 3600).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "manual_quick", "product": "claude_code",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Claude Code",
            "remaining_percent": 1, "reset_at": now + 4 * 86400,
        })
        self.assertTrue(self.b.claude_on_weekly_pace(1))  # unknown, nothing running: one may start
        self.b._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, model) "
            "VALUES (1, 1, 'x', 'working', ?, ?, 'claude')", (now, now))
        self.assertFalse(self.b.claude_on_weekly_pace(1))  # one is already going

    def test_claude_first_switch_keeps_background_on_claude(self):
        self.alive()
        self.b.set_setting(1, "background_runner", "claude")
        build = self.b.start(self.chats.create("background")["id"], "work", report_id=5, chained=True)
        self.assertEqual((build["status"], build["model"]), ("starting", "claude"))
        self.assertEqual(self.dispatched, [build["id"]])

    def test_codex_limit_pauses_only_its_lane(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        first = self.queue("a")
        self.assertEqual(self.b.codex_checkin(), first)
        self.b.update(first, status="failed", reply="Limit.", plan_limit=True, limit_reset=time.time() + 3600)
        self.assertTrue(self.b.codex_paused_until(1))
        self.assertTrue(self.b.paused_until(1))  # Claude's own pause is unchanged (still its own reset)
        self.queue("b")
        self.assertIsNone(self.b.codex_checkin())
        self.assertIn("Codex's limit is reached too", self.b.always_on(1)["paused"])

    def test_codex_limit_does_not_pause_claude(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        build = self.queue("a")
        self.b.codex_checkin()
        self.b.set_setting(1, "paused_until", "0")
        self.b.update(build, status="failed", reply="Limit.", plan_limit=True)
        self.assertEqual(self.b.paused_until(1), 0)
        self.assertTrue(self.b.codex_paused_until(1))

    def test_claude_reset_sends_new_builds_back_to_claude(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        build = self.queue("a")
        self.b.codex_checkin()
        waiting = self.queue("b")
        self.b.set_setting(1, "paused_until", "0")
        self.b.drain(1)
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.b._row(waiting)["model"], "codex")
        self.assertEqual(self.b._row(build)["model"], "codex")  # the running one finishes where it started

    def test_the_status_line_says_codex_is_building(self):
        self.alive()
        self.b.pause_for_limit(1, time.time() + 7200)
        self.b.codex_checkin()
        self.assertIn("Codex is building", self.b.always_on(1)["paused"])

    def test_local_work_requires_an_approved_advertised_repo_and_current_lives_in(self):
        project = self.db.add_project("Local", "")
        Repos(self.db).set_lives_in(project, "local:calcium-explorer")
        Board(self.db).set_execution_requirements(project, ["pc_repo"])
        self.b.set_setting(1, "codex_seen", time.time())
        chat = self.chats.create("local")["id"]
        number = self.b._queue_project(1, chat, "work", project, idle=True).lastrowid
        self.b._set(number, model="codex")
        self.assertIsNone(self.b.codex_work({"dieter_repo": True})["build"])
        work = self.b.codex_work({"dieter_repo": True, "local_repos": ["calcium-explorer", "unknown"]})
        self.assertEqual(work, {"build": number, "repo": "", "local_repo": "calcium-explorer", "slots_setting": 1})

    def test_changed_or_organization_owned_local_repo_is_refused(self):
        project = self.db.add_project("Local", "")
        homes = Repos(self.db)
        homes.set_lives_in(project, "local:dieter-research")
        Board(self.db).set_execution_requirements(project, ["pc_repo"])
        chat = self.chats.create("local")["id"]
        number = self.b._queue_project(1, chat, "work", project, idle=True).lastrowid
        self.b._set(number, model="codex")
        homes.set_lives_in(project, "local:not-approved")
        self.assertIsNone(self.b.codex_work({"local_repos": ["dieter-research"]})["build"])

    def test_connector_requirement_needs_connector_capability(self):
        report = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (user_id, title, raw_feedback, status) VALUES (1, 'r', 'd', 'in_progress')"
        ).lastrowid
        self.db.connect().execute(
            "CREATE TABLE IF NOT EXISTS studio_execution_requirements (report_id INTEGER PRIMARY KEY, requirements_json TEXT)"
        )
        self.db.connect().execute("INSERT INTO studio_execution_requirements VALUES (?, ?)",
                                  (report, '[\"dieter_connector\"]'))
        self.db._commit()
        self.b.set_setting(1, "codex_seen", time.time())
        build = self.b.start(self.chats.create("connector")["id"], "work", report_id=report, idle=True)
        self.assertIsNone(self.b.codex_work({"dieter_repo": True})["build"])
        self.assertEqual(self.b.codex_work({"dieter_repo": True, "dieter_connector": True})["build"], build["id"])

    def test_studio_139_report_pc_work_goes_to_a_pc_worker(self):
        # A report whose next step needs his PC runs on the laptop worker's Dieter checkout, never Claude in the cloud.
        report = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (user_id, title, raw_feedback, status) VALUES (1, 'r', 'd', 'in_progress')"
        ).lastrowid
        self.db.connect().execute(
            "CREATE TABLE IF NOT EXISTS studio_execution_requirements (report_id INTEGER PRIMARY KEY, requirements_json TEXT)"
        )
        self.db.connect().execute("INSERT INTO studio_execution_requirements VALUES (?, ?)", (report, '["pc_repo"]'))
        self.db._commit()
        self.b.set_setting(1, "codex_seen", time.time())
        build = self.b.start(self.chats.create("pc")["id"], "work", report_id=report, idle=True)
        self.assertFalse(self.b.can_run(self.b._row(build["id"]), "claude"))
        self.assertEqual(self.b.codex_work({"dieter_repo": True})["build"], build["id"])


if __name__ == "__main__":
    unittest.main()
