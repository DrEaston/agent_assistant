"""When Claude runs out without saying so, Dieter still notices and Codex carries on (Studio #77, Dec 6).

On Dec 6 ten Claude builds failed in under a minute each; none was read as the plan limit, so nothing went to Codex
and five things ended up "failed twice" (stuck). These tests cover the fixes: three fast failures in a row count as
the limit, "Hand everything to Codex", "Claude was out: try again", no project rebuild while its pull request is open,
automerge holding build-system changes, and the worker's self-test.
"""

import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id

ROOT = Path(__file__).resolve().parents[1]


class LimitBreakerTests(unittest.TestCase):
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
        self.pr = "open"
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append, pr_state=lambda w: self.pr)
        # These fixtures exercise detection of Claude failures, independent of #151's Codex-first default.
        self.b.set_setting(1, "runner_preference", "claude")

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def queue(self, name):
        return self.b.start(self.chats.create(name)["id"], "work")["id"]

    def fail(self, build, after=40):
        """The run calls back failed `after` seconds after it started, with no word about a limit."""
        self.b._set(build, created_at=time.time() - after)
        self.b.update(build, status="failed", reply="Claude Code didn't finish this one.")

    def test_studio_077_three_fast_failures_hand_work_to_codex(self):
        self.b.set_setting(1, "codex_seen", time.time())
        a, b, c = self.queue("a"), self.queue("b"), self.queue("c")
        self.fail(a)
        self.fail(b)
        self.assertFalse(self.b.paused_until(1))  # two could be bad luck
        self.fail(c)
        self.assertTrue(self.b.paused_until(1))
        self.assertEqual([self.b._row(x)["plan_limit"] for x in (a, b, c)], [1, 1, 1])
        self.assertEqual(self.b._row(c)["status"], "queued")
        self.assertEqual(self.b.codex_checkin(), c)  # the worker takes the same build

    def test_a_slow_failure_or_a_finished_build_breaks_the_streak(self):
        a, b, c = self.queue("a"), self.queue("b"), self.queue("c")
        self.fail(a, after=900)  # a real failure, ten-plus minutes in
        self.fail(b)
        self.fail(c)
        self.assertFalse(self.b.paused_until(1))
        self.assertEqual(self.b._row(c)["status"], "failed")

    def test_limit_failures_dont_make_anything_stuck(self):
        chat = self.chats.create("report")["id"]
        for _ in range(2):
            build = self.b.start(chat, "work")["id"]
            self.b._set(build, report_id=9)
            self.fail(build)
        self.assertTrue(self.b.failed_twice(report_id=9))
        self.assertEqual(self.b.forgive_quick_failures(1), 2)
        self.assertFalse(self.b.failed_twice(report_id=9))

    def test_a_long_failure_stays_stuck(self):
        chat = self.chats.create("report")["id"]
        for _ in range(2):
            build = self.b.start(chat, "work")["id"]
            self.b._set(build, report_id=9)
            self.fail(build, after=900)
        self.b.forgive_quick_failures(1)
        self.assertTrue(self.b.failed_twice(report_id=9))

    def test_hand_everything_to_codex_takes_the_latest_failure_of_each_thing(self):
        self.b.set_setting(1, "codex_seen", time.time())
        chat_a, chat_b = self.chats.create("a")["id"], self.chats.create("b")["id"]
        older = self.b.start(chat_a, "work")["id"]
        self.fail(older)
        newer = self.b.start(chat_a, "again")["id"]
        self.fail(newer)
        other = self.b.start(chat_b, "work")["id"]
        self.fail(other, after=900)
        result = self.b.handoff_all(1)
        self.assertEqual(sorted(result["queued"]), sorted([newer, other]))
        self.assertEqual(result["forgiven"], 2)
        self.assertTrue(result["claude_paused_until"])
        self.assertEqual(self.b._row(older)["status"], "failed")
        self.assertIn(self.b.codex_checkin(), (newer, other))

    def test_hand_everything_needs_a_signed_in_user(self):
        with self.assertRaises(ValueError):
            self.b.handoff_all(None)

    def test_a_project_isnt_rebuilt_while_its_pull_request_is_open(self):
        build = self.b.start_idle_project(13, "Calcium viewer")
        row = self.b._row(self.b._latest_for("project_id", 13)["id"])
        self.b._set(row["id"], status="replied", pull_request=2)
        self.pr = "open"
        self.assertFalse(self.b.project_eligible(13))
        self.pr = "merged"
        self.assertTrue(self.b.project_eligible(13))
        self.assertIn(build, ("starting", "queued"))

    def test_an_unchanged_empty_project_waits_for_new_activity(self):
        project = self.db.add_project("An idle project")
        self.b.start_idle_project(project, "An idle project")
        build = self.b._latest_for("project_id", project)
        self.b.update(build["id"], reply="There is nothing to build while this waits on Curtis.")
        self.b.remember_project_state(build["id"])
        self.assertFalse(self.b.project_eligible(project))
        self.db.add_note(project, "Something changed.")
        self.assertTrue(self.b.project_eligible(project))
        self.b.remember_project_state(build["id"])
        self.b._conn().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?",
                               (time.time() - 86401, build["id"]))
        self.db._commit()
        self.assertFalse(self.b.project_eligible(project))
        self.db.add_note(project, "The dependency changed.")
        self.assertTrue(self.b.project_eligible(project))

    def test_token_authed_project_reply_preserves_waiting_state_for_cooldown(self):
        from apps.assistant.board import Board
        from database import reset_current_user_id, set_current_user_id

        project = self.db.add_project("Prospective tracker")
        Board(self.db).set_waiting(project, "nobody", "Ready to pick up.")
        self.b.start_idle_project(project, "Prospective tracker")
        build = self.b._latest_for("project_id", project)
        self.b.update(build["id"], reply="Checked live evidence; two eligible pairs remain.")
        # Simulate token-authenticated /chat/api/builds/{id}/update where no session user is set.
        tok = set_current_user_id(None)
        try:
            self.b.remember_project_state(build["id"])
        finally:
            reset_current_user_id(tok)
        self.assertFalse(self.b.project_eligible(project))


class HoldBuildSystemTests(unittest.TestCase):
    def pattern(self):
        text = (ROOT / ".github" / "workflows" / "automerge.yml").read_text(encoding="utf-8")
        raw = re.search(r"BUILD_SYSTEM: '([^']+)'", text).group(1)
        return re.compile(raw.replace("\\\\", "\\"))

    def test_safety_workflows_are_held(self):
        held = self.pattern()
        for path in (".github/workflows/deploy.yml", ".github/workflows/undo.yml", ".github/workflows/automerge.yml"):
            self.assertTrue(held.search(path), path)

    def test_build_system_changes_merge_themselves_now(self):
        """Curtis, Dec 8: turn off merge approvals; only the ship-and-roll-back workflows still wait for him."""
        held = self.pattern()
        for path in ("core/chat/builds.py", "scripts/codex_build_worker.py", "scripts/install_codex_worker.ps1",
                     "docs/build_prompt.md", ".github/scripts/dieter_chat.py", ".github/workflows/ci.yml",
                     "apps/trainer/legload.py", "core/chat/routes.py", "docs/claude_runs.md", "tests/test_x.py"):
            self.assertFalse(held.search(path), path)

    def test_every_agent_is_told(self):
        for name in ("CLAUDE.md", "AGENTS.md"):
            self.assertIn("undo.yml", (ROOT / name).read_text(encoding="utf-8"), name)


class WorkerSelfTestTests(unittest.TestCase):
    def setUp(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("codex_worker_st", ROOT / "scripts" / "codex_build_worker.py")
        self.w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.w)

    def runner(self, failing=()):
        class Done:
            def __init__(self, code):
                self.returncode = code

        return lambda cmd, cwd, **kw: Done(1 if any(f in " ".join(map(str, cmd)) for f in failing) else 0)

    def test_ok_when_everything_runs(self):
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t", "DIETER_CODEX": "codex"}):
            self.assertEqual(self.w.self_test(self.runner()), "ok")

    def test_says_which_check_failed(self):
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "t", "DIETER_CODEX": "codex"}):
            self.assertEqual(self.w.self_test(self.runner(failing=("auth",))), "failed: gh sign-in")

    def test_needs_the_token(self):
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": ""}):
            self.assertIn("DIETER_BUILD_TOKEN", self.w.self_test(self.runner()))


class ClaudeTelemetryTests(unittest.TestCase):
    def test_cloud_runner_records_explicitly_unavailable_counts(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "dieter_chat_telemetry", ROOT / ".github" / "scripts" / "dieter_chat.py")
        helper = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {"BUILD_ID": "77"}):
            spec.loader.exec_module(helper)
        calls = []
        with mock.patch.dict(os.environ, {"CLAUDE_OUTCOME": "success", "GITHUB_ACTIONS": "true",
                                          "GITHUB_RUN_ID": "123"}, clear=False):
            self.assertTrue(helper.report_claude_token_availability(
                lambda method, body, path: calls.append((method, body, path))))
        self.assertEqual(("POST", "/token-usage"), (calls[0][0], calls[0][2]))
        self.assertEqual(("claude_cloud", "123", "unavailable"),
                         tuple(calls[0][1][name] for name in ("runner", "session_id", "availability")))
        self.assertNotIn("input_tokens", calls[0][1])


if __name__ == "__main__":
    unittest.main()
