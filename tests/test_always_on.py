"""Always on: Claude keeps working within the plan's limits (Studio #69)."""

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class AlwaysOnTests(unittest.TestCase):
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
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append, pr_state=lambda w: "open")
        self.log, self.areas = [], {}

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def start_report(self, report_id):
        area = self.areas.get(report_id, "")
        self.log.append(("report", report_id))
        chat = self.chats.create(f"Report {report_id}")["id"]
        return self.builds.start(chat, "work", report_id=report_id, area=area, idle=True)["status"] == "starting"

    def start_project(self, project_id, name, note):
        self.log.append(("project", project_id))
        return self.builds.start_idle_project(project_id, name, note) == "starting"

    def pick(self, reports=(), projects=()):
        self.areas.update({r["id"]: r["area"] for r in reports})
        return self.builds.idle_pick(1, list(reports), self.start_report, list(projects), self.start_project)

    def test_one_slot_stops_before_considering_another_report(self):
        self.builds.pr_state = lambda w: "open"
        self.assertEqual(self.pick(reports=[{"id": 5, "area": "Kitchen"}, {"id": 6, "area": "Kitchen"}]), 1)
        self.assertEqual(self.pick(reports=[{"id": 6, "area": "Kitchen"}]), 0)
        self.assertEqual(self.builds.why_not, [])
        options = self.builds.provider_options({"report_id": 6, "user_id": 1}, 1)
        self.assertIn("no free slot", next(o for o in options if o["provider"] == "claude")["reasons"])

    def test_codex_provider_options_recognizes_pc_repo_and_gpu_requirements(self):
        from apps.issues.store import StudioStore

        issues = StudioStore(self.db)
        created = self.db.add_app_feedback_report(
            "PC report", "Build system", "", "", "tester", "tester@example.com", "Needs local repo"
        )
        report_id = created["id"] if isinstance(created, dict) else int(created)
        issues.set_execution_requirements(report_id, ["pc_repo", "dieter_connector"])
        self.builds.codex_checkin({
            "worker_id": "laptop/slot-1",
            "dieter_repo": True,
            "dieter_connector": True,
            "on_pc": True,
            "gpu": False,
        })
        options = self.builds.provider_options({"report_id": report_id, "user_id": 1, "automatic": True}, 1)
        codex = next(o for o in options if o["provider"] == "codex")
        self.assertTrue(codex["can_run"], codex["reasons"])
        self.assertEqual(codex["reasons"], [])

        gpu_created = self.db.add_app_feedback_report(
            "GPU report", "Assistant", "", "", "tester", "tester@example.com", "Needs GPU"
        )
        gpu_report_id = gpu_created["id"] if isinstance(gpu_created, dict) else int(gpu_created)
        issues.set_execution_requirements(gpu_report_id, ["pc_repo", "needs_gpu"])
        options_no_gpu = self.builds.provider_options({"report_id": gpu_report_id, "user_id": 1, "automatic": True}, 1)
        self.assertIn("missing needs_gpu", next(o for o in options_no_gpu if o["provider"] == "codex")["reasons"])

        self.builds.codex_checkin({
            "worker_id": "desktop/slot-1",
            "dieter_repo": True,
            "on_pc": True,
            "gpu": True,
        })
        options_gpu = self.builds.provider_options({"report_id": gpu_report_id, "user_id": 1, "automatic": True}, 1)
        self.assertTrue(next(o for o in options_gpu if o["provider"] == "codex")["can_run"])

    def test_live_antigravity_worker_auto_picks_when_claude_and_codex_are_paused(self):
        from apps.issues.store import StudioStore

        issues = StudioStore(self.db)
        created = self.db.add_app_feedback_report(
            "PC report for Antigravity", "Build system", "", "", "tester", "tester@example.com", "Needs PC"
        )
        report_id = created["id"] if isinstance(created, dict) else int(created)
        issues.set_execution_requirements(report_id, ["pc_repo", "dieter_connector"])
        self.builds.pause_for_limit(1)
        self.builds.pause_codex(1)
        agy_caps = {
            "worker_id": "antigravity/slot-1",
            "dieter_repo": True,
            "dieter_connector": True,
            "on_pc": True,
            "gpu": False,
        }
        self.assertIsNone(self.builds.runner_work("antigravity", agy_caps)["build"])
        self.assertTrue(self.builds.antigravity_alive(1))
        self.assertTrue(self.builds.idle_room(1))

        options = self.builds.provider_options({"report_id": report_id, "user_id": 1, "automatic": True}, 1)
        agy = next(o for o in options if o["provider"] == "antigravity")
        self.assertFalse(agy["can_run"], agy["reasons"])
        self.assertIn("pc_repo", " ".join(agy["reasons"]))
        # Ordinary repository work is still available when other lanes pause.
        issues.set_execution_requirements(report_id, [])
        self.assertEqual(self.builds.preferred_provider({"report_id": report_id, "user_id": 1, "automatic": True}, 1), "antigravity")

        chat = self.chats.create(f"Report {report_id}")["id"]
        queued = self.builds.start(chat, "work", report_id=report_id, area="Build system", idle=True)
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(self.dispatched, [])
        claimed = self.builds.runner_work("antigravity", agy_caps)
        self.assertEqual(claimed["build"], queued["id"])

    def test_studio_131_warns_after_two_idle_hours_with_skip_reasons(self):
        from core.chat import routes

        candidates = [{"id": 6, "area": "Kitchen"}]
        reasons = ["report 6: area kitchen already has a build"]
        self.assertEqual(routes._note_idle(self.builds, 1, candidates, reasons, now=1000), "")
        self.assertEqual(routes._note_idle(self.builds, 1, candidates, reasons, now=8199), "")
        warning = routes._note_idle(self.builds, 1, candidates, reasons, now=8200)
        self.assertIn("report 6", warning)
        self.assertEqual(self.builds.always_on(1)["idle_warning"], warning)

    def test_studio_364_notifies_once_after_an_hour_without_a_capable_runner(self):
        from core.chat import routes

        candidates = [{"id": 364, "title": "Made-up blocked work", "area": "Build system",
                       "execution_requirements": ["pc_repo", "dieter_connector"]}]
        reasons = ["report 364: needs something no available runner has"]
        notifications = mock.Mock()
        with mock.patch("core.notify.routes.store", return_value=notifications):
            routes._note_idle(self.builds, 1, candidates, reasons, now=1000)
            routes._note_idle(self.builds, 1, candidates, reasons, now=4599)
            notifications.post.assert_not_called()
            routes._note_idle(self.builds, 1, candidates, reasons, now=4600)
            routes._note_idle(self.builds, 1, candidates, reasons, now=8200)

        args = notifications.post.call_args.args  # later sweeps only refresh the same item
        self.assertEqual({c.args[2] for c in notifications.post.call_args_list}, {"missing-runner:laptop"})
        self.assertEqual(args[2], "missing-runner:laptop")
        self.assertIn("laptop worker is offline", args[3])
        self.assertEqual(args[4], "/apps/issues/364")
        self.assertIn("#364", args[5])
        self.assertIn("Dieter Codex worker", args[5])

    def test_studio_368_one_item_for_many_reports_and_clears_on_check_in(self):
        from core.chat import routes

        candidates = [{"id": i, "title": "T", "area": "A"} for i in (351, 360)]
        reasons = [f"report {i}: needs something no available runner has" for i in (351, 360)]
        notifications = mock.Mock()
        with mock.patch("core.notify.routes.store", return_value=notifications):
            routes._note_idle(self.builds, 1, candidates, reasons, now=1000)
            routes._note_idle(self.builds, 1, candidates, reasons, now=4700)
            self.assertEqual(notifications.post.call_count, 1)
            self.assertIn("#351, #360", notifications.post.call_args.args[5])
            routes._note_idle(self.builds, 1, candidates, [], now=4800)
        notifications.done.assert_any_call(1, "missing-runner:laptop")

    def test_studio_364_starting_report_clears_its_notification(self):
        from core.chat import routes

        notifications = mock.Mock()
        with mock.patch("core.notify.routes.store", return_value=notifications):
            routes._clear_missing_runner_notification(self.builds, 1, 364)

        notifications.done.assert_called_once_with(1, "missing-runner:report:364")
        self.assertEqual(self.builds.setting(1, "missing_runner_since:364", "missing"), "")

    def test_studio_069_reports_first_then_projects_with_three_slots(self):
        reports = [{"id": 5, "area": "A"}, {"id": 6, "area": "B"}]
        projects = [{"id": 1, "name": "P1"}, {"id": 2, "name": "P2"}]
        self.assertEqual(self.pick(reports, projects), 1)
        self.assertEqual(self.log, [("report", 5)])
        self.assertEqual(self.pick(reports, projects), 0)  # full

    def test_while_claude_is_paused_codex_gets_one_build_at_a_time(self):
        self.builds.pause_for_limit(1)
        reports = [{"id": 5, "area": "A"}, {"id": 6, "area": "B"}]

        def start(report_id):  # as sweep_idle does: a queued build counts as started
            self.log.append(("report", report_id))
            chat = self.chats.create(f"Report {report_id}")["id"]
            return self.builds.start(chat, "work", report_id=report_id, idle=True)["status"] in ("starting", "queued")

        def pick():
            return self.builds.idle_pick(1, reports, start, [{"id": 1, "name": "P", "repo": "o/r"}], self.start_project)

        self.assertEqual(pick(), 0)  # no Codex worker: nothing is picked
        self.builds.set_setting(1, "codex_seen", time.time())
        self.assertEqual(pick(), 1)
        self.assertEqual(self.log, [("report", 5)])
        self.assertEqual(pick(), 0)  # one is waiting for Codex: no more
        self.assertEqual(self.builds.codex_checkin(), self.builds._latest_for("report_id", 5)["id"])  # the worker takes it
        self.assertEqual(self.dispatched, [])  # Claude's workflow isn't started while paused

    def test_a_held_build_does_not_starve_independent_codex_work(self):
        held = self.builds.start(self.chats.create("Held")['id'], "security work", report_id=20,
                                 area="Build system")
        self.builds.declare_claims(held["id"], [".github/workflows/deploy.yml"])
        self.builds.update(held["id"], reply="The safety change is held.", pull_request=670,
                           branch="chat-held-safety")
        self.builds.pause_for_limit(1)
        for slot in (1, 2):
            self.assertIsNone(self.builds.codex_checkin({
                "worker_id": f"laptop/slot-{slot}", "slots": 2, "dieter_repo": True,
            }))

        reports = [{"id": 21, "area": "Build system"}, {"id": 22, "area": "Assistant"}]

        def queue(report_id):
            self.log.append(("report", report_id))
            chat = self.chats.create(f"Report {report_id}")["id"]
            result = self.builds.start(chat, "work", report_id=report_id,
                                       area=self.areas[report_id], idle=True)
            return result["status"] in ("starting", "queued")

        self.areas.update({r["id"]: r["area"] for r in reports})
        self.assertEqual(self.builds.idle_pick(1, reports, queue, [], self.start_project), 1)
        self.assertEqual(self.log, [("report", 22)])
        self.assertTrue(any("report 21: waiting for build" in reason for reason in self.builds.why_not))
        queued = self.builds._latest_for("report_id", 22)
        self.assertEqual((queued["status"], queued["model"], queued["builder_lane"]), ("queued", "codex", ""))

    def test_never_two_on_the_same_area(self):
        reports = [{"id": 5, "area": "Assistant"}, {"id": 6, "area": "assistant"}, {"id": 7, "area": "Kitchen"}]
        n = self.pick(reports)
        self.assertEqual((n, self.log), (1, [("report", 5)]))

    def test_a_replied_report_is_picked_up_again_unless_its_pull_request_is_waiting(self):
        done = self.builds.start(self.chats.create("x")["id"], "w", report_id=5)
        self.builds.update(done["id"], reply="Did a step, nothing to decide.")
        self.assertEqual(self.pick([{"id": 5, "area": ""}]), 1)  # replied, no pull request: next thing
        self.builds.update(self.builds._latest_for("report_id", 5)["id"], reply="Did the next step.")
        waiting = self.builds.start(self.chats.create("w")["id"], "w", report_id=8)
        self.builds.update(waiting["id"], reply="Opened it.", pull_request=90)
        self.assertEqual(self.pick([{"id": 8, "area": ""}]), 0)  # pull request still open
        self.builds.pr_state = lambda w: "merged"
        self.assertEqual(self.pick([{"id": 8, "area": ""}]), 1)  # merged: on to the next step
        self.builds.update(self.builds._latest_for("report_id", 8)["id"], reply="Did the next step.")
        for _ in range(2):
            b = self.builds.start(self.chats.create("y")["id"], "w", report_id=6)
            self.builds.update(b["id"], status="failed", reply="Broke.")
        self.assertTrue(self.builds.failed_twice(report_id=6))
        self.assertEqual(self.pick([{"id": 6, "area": ""}]), 0)
        self.assertEqual(len(self.builds.stuck(1)), 1)
        one = self.builds.start(self.chats.create("z")["id"], "w", report_id=7)
        self.builds.update(one["id"], status="failed", reply="Broke.")
        self.assertEqual(self.pick([{"id": 7, "area": ""}]), 1)

    def test_studio_118_nothing_to_build_reply_is_not_restarted(self):
        b = self.builds.start(self.chats.create("x")["id"], "w", report_id=5)
        self.builds.update(b["id"], reply="Nothing new to build, needs a live check and marking done.")
        self.assertEqual(self.pick([{"id": 5, "area": ""}]), 0)
        self.db.connect().execute("UPDATE dieter_chat_builds SET created_at = ? WHERE id = ?",
                                  (time.time() - 90000, b["id"]))
        self.db._commit()
        again = self.builds.start(self.chats.create("y")["id"], "w", report_id=5)  # he starts it himself
        self.builds.update(again["id"], reply="Did the next step, nothing to decide.")
        self.assertEqual(self.pick([{"id": 5, "area": ""}]), 1)
        self.assertTrue(chat_builds.nothing_to_build("Only a live check is left."))
        self.assertFalse(chat_builds.nothing_to_build("Built it and opened a pull request."))

    def test_studio_128_wrong_repo_reply_is_an_empty_run(self):
        reply = "This work belongs in dieter-research, so I changed nothing in this repo."
        self.assertEqual(chat_builds.empty_outcome(reply), "wrong_repo")
        self.assertEqual(chat_builds.empty_outcome("It lives in a different repository."), "wrong_repo")
        self.assertTrue(chat_builds.nothing_to_build("I changed nothing."))
        self.assertEqual(chat_builds.empty_outcome("Built it and opened a pull request."), "")

    def test_a_plan_limit_pauses_everything_until_its_reset(self):
        b = self.builds.start(self.chats.create("x")["id"], "w", report_id=5)
        reset = time.time() + 7200
        self.builds.update(b["id"], status="failed", reply="Limit.", plan_limit=True, limit_reset=reset)
        self.assertAlmostEqual(self.builds.paused_until(1), reset, delta=1)
        self.assertIn("Paused: Claude plan limit, resumes ~", self.builds.always_on(1)["paused"])
        self.assertEqual(self.pick([{"id": 9, "area": ""}]), 0)
        self.assertFalse(self.builds.failed_twice(report_id=5))  # a limit isn't a failure
        later = self.builds.start(self.chats.create("y")["id"], "w", report_id=8)  # report builds wait too
        self.assertEqual(later["status"], "queued")
        with mock.patch("time.time", return_value=time.time() + 8000):
            self.assertEqual(self.builds.paused_until(1), 0)

    def test_unknown_or_silly_reset_pauses_an_hour(self):
        self.builds._conn()  # Finish first-use schema setup before timing the pause.
        for pause in (self.builds.pause_for_limit, self.builds.pause_antigravity):
            for reset in (None, "soon", time.time() - 5, time.time() + 90 * 86400):
                with self.subTest(lane=pause.__name__, reset=reset):
                    until = pause(1, reset)
                    self.assertAlmostEqual(until - time.time(), chat_builds.PAUSE_DEFAULT, delta=5)
            known_reset = time.time() + 900
            self.assertEqual(pause(1, known_reset), known_reset)

    def test_the_off_switch_and_the_daily_cap(self):
        self.builds.set_setting(1, "keep_working", "0")
        self.assertEqual(self.pick([{"id": 5, "area": ""}]), 0)
        self.builds.set_setting(1, "keep_working", "1")
        self.assertTrue(self.builds.always_on(1)["on"])
        with mock.patch.object(chat_builds, "IDLE_PER_DAY", 1):
            self.assertEqual(self.pick([{"id": 5, "area": "A"}, {"id": 6, "area": "B"}]), 1)

    def test_a_project_is_picked_at_most_its_daily_limit(self):
        with mock.patch.object(chat_builds, "MAX_RUNNING", 9):
            for _ in range(chat_builds.IDLE_PER_PROJECT_DAY + 2):
                self.pick(projects=[{"id": 1, "name": "P"}])
                for b in list(self.builds.running(1)):
                    self.builds.update(b["id"], reply="Done.")
                    # earlier today, not this hour: Studio #211's hourly stop isn't what this tests
                    self.builds._set(b["id"], created_at=time.time() - 3700)
        self.assertEqual(self.log.count(("project", 1)), chat_builds.IDLE_PER_PROJECT_DAY)

    def test_credits_reminder_can_be_dismissed(self):
        self.assertTrue(self.builds.always_on(1)["credits_reminder"])
        self.builds.set_setting(1, "credits_reminder", "dismissed")
        self.assertFalse(self.builds.always_on(1)["credits_reminder"])


class PlanLimitDetectionTests(unittest.TestCase):
    def script(self):
        spec = importlib.util.spec_from_file_location("dieter_chat_script", Path(".github/scripts/dieter_chat.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_the_merged_pull_request_is_found_from_the_branch(self):
        script = self.script()
        with mock.patch.object(script, "github", return_value=[{"number": 9, "merged_at": None},
                                                               {"number": 8, "merged_at": "2026-12-06T03:00:00Z"}]) as gh:
            self.assertEqual(script.merged_pull_request("chat-79-codex-lane"), 8)
        self.assertIn("head=DrEaston:chat-79-codex-lane", gh.call_args.args[0])
        self.assertIsNone(script.merged_pull_request("bad branch;rm"))
        with mock.patch.object(script, "github", side_effect=OSError):
            self.assertIsNone(script.merged_pull_request("chat-1-x"))

    def test_the_merged_pull_request_is_found_from_the_build_number_when_the_branch_is_missing(self):
        script = self.script()
        pulls = [{"number": 5, "merged_at": "x", "head": {"ref": "chat-7-other"}},
                 {"number": 6, "merged_at": "x", "head": {"ref": "chat-100-audit"}}]
        with mock.patch.object(script, "BUILD", "100"), mock.patch.object(script, "github", return_value=pulls):
            self.assertEqual(script.merged_pull_request(""), 6)
            self.assertEqual(script.merged_pull_request(None), 6)

    def test_limit_message_and_reset_time(self):
        script = self.script()
        rejected = '{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","resetsAt":1790000000}}'
        self.assertEqual(script.limit_info(rejected + '\n' + 'x' * 4000), (True, 1790000000))
        self.assertEqual(script.limit_info(rejected.replace("rejected", "allowed_warning")), (False, None))
        self.assertEqual(script.limit_info("Credit balance is too low"), (True, None))
        self.assertEqual(script.limit_info("x" * 9000 + "Claude AI usage limit reached|1790000000"), (True, 1790000000))
        self.assertEqual(script.limit_info("You've hit your usage limit."), (True, None))
        self.assertEqual(script.limit_info("Error: tests failed"), (False, None))

    def test_failed_run_without_output_reports_failure_when_reply_is_missing(self):
        script = self.script()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, RUNNER_TEMP=tmp, CLAUDE_OUTCOME="failure"), \
                mock.patch.object(script, "REPLY_FILE", Path(tmp) / "missing.json"), \
                mock.patch.object(script, "report_claude_token_availability"), \
                mock.patch.object(script, "dieter") as post:
            self.assertEqual(script.read_limit(), (False, None))
            script.reply()
        post.assert_called_once_with("POST", mock.ANY)
        payload = post.call_args.args[1]
        self.assertEqual(payload["status"], "failed")
        self.assertIs(payload["plan_limit"], False)
        self.assertIsNone(payload["limit_reset"])

    def test_only_failed_runs_use_the_rate_limit_event(self):
        script = self.script()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, RUNNER_TEMP=tmp, CLAUDE_OUTCOME="failure"):
            (Path(tmp) / "claude-execution-output.json").write_text(
                '{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","resetsAt":1790000000}}',
                encoding="utf-8")
            self.assertEqual(script.read_limit(), (True, 1790000000))
            os.environ["CLAUDE_OUTCOME"] = "success"
            self.assertEqual(script.read_limit(), (False, None))

    def test_reply_reports_the_pull_request_before_waiting_for_tests(self):
        script = self.script()
        posts = []
        reply = {"reply": "Ready.", "pull_request": 42, "title": "Held change", "what": "Waiting for approval."}
        with mock.patch.object(script, "dieter", side_effect=lambda method, data=None, path="": posts.append(data)), \
                mock.patch.object(script, "tests_result", return_value="passed") as tests, \
                mock.patch("builtins.open", mock.mock_open(read_data=__import__("json").dumps(reply))):
            script.reply()
        self.assertEqual(posts[0], {"status": "working", "pull_request": 42,
                                    "title": "Held change", "what": "Waiting for approval."})
        self.assertEqual(posts[1]["status"], "replied")
        tests.assert_called_once_with(42)


class PickerSourcesTests(unittest.TestCase):
    def test_reports_waiting_on_him_are_left_out(self):
        from apps.issues import routes

        with mock.patch.object(routes, "ready_reports", return_value=[{"id": 1, "area": "A", "open_questions": 1},
                                                                       {"id": 2, "area": "B", "open_questions": 0}]):
            self.assertEqual(routes.idle_reports(), [{"id": 2, "title": "", "area": "B",
                                                       "execution_requirements": []}])

    def test_projects_waiting_on_claude_come_before_ready_ones_and_never_waiting_on_him(self):
        from apps.assistant import project_builds

        board = mock.Mock()
        board.panels.return_value = [
            {"id": 1, "name": "Q", "waiting_on": "you", "open": 3, "next": "", "waiting_note": ""},
            {"id": 2, "name": "C", "waiting_on": "claude", "open": 0, "next": "", "waiting_note": "answered"},
            {"id": 3, "name": "N", "waiting_on": "nobody", "open": 2, "next": "do it", "waiting_note": ""},
            {"id": 4, "name": "E", "waiting_on": "nobody", "open": 0, "next": "", "waiting_note": ""}]
        self.assertEqual([p["id"] for p in project_builds.idle_projects(board)], [2, 3])


if __name__ == "__main__":
    unittest.main()
