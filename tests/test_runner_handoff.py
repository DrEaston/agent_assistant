"""Claude and Codex each take only work they can do (Studio #119). Made-up data only."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from apps.issues.store import StudioStore
from core.chat import builds as chat_builds
from core.chat import lanes, routes
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class RunnerHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "h.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.dispatched = []
        self.b = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append, pr_state=lambda w: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, requirements=()):
        cur = self.db.connect().execute("INSERT INTO app_feedback_reports (title, raw_feedback, user_id) VALUES ('t', 'x', 1)")
        self.db._commit()
        if requirements:
            self.studio.set_execution_requirements(cur.lastrowid, list(requirements))
        return cur.lastrowid

    def start(self, report_id, area="a"):
        return self.b.start(self.chats.create("c")["id"], "work", report_id=report_id, area=area)

    # 1. one can_run for every start path
    def test_studio_108_connector_work_waits_for_a_capable_runner(self):
        report = self.report(["dieter_connector"])
        build = self.start(report)
        self.assertEqual(build["status"], "queued")
        self.assertEqual(self.dispatched, [])
        self.b.drain(1)
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.b._row(build["id"])["status"], "queued")

    def test_claude_still_starts_plain_dieter_work(self):
        self.assertEqual(self.start(self.report())["status"], "starting")
        self.assertEqual(len(self.dispatched), 1)

    def test_only_a_worker_with_the_capability_takes_it(self):
        build = self.start(self.report(["dieter_connector"]))["id"]
        self.assertIsNone(self.b.codex_checkin({"dieter_repo": True}))
        self.assertEqual(self.b.codex_checkin({"dieter_repo": True, "dieter_connector": True}), build)
        self.assertEqual(self.b._row(build)["model"], "codex")

    def test_gpu_work_waits_for_a_gpu_worker(self):
        build = self.start(self.report(["needs_gpu"]))["id"]
        self.assertIsNone(self.b.codex_checkin({"dieter_repo": True, "gpu": False}))
        self.assertEqual(self.b.codex_checkin({"dieter_repo": True, "gpu": True}), build)

    def test_the_picker_skips_what_no_runner_can_do(self):
        report = self.report(["dieter_connector"])
        started = []
        self.b.idle_pick(1, [{"id": report, "area": "a"}], lambda i: started.append(i) or True, [], lambda *a: True)
        self.assertEqual(started, [])
        self.assertTrue(any("no available runner" in w for w in self.b.why_not))

    # 2. alive while building
    def test_a_running_codex_build_keeps_the_worker_alive(self):
        self.b.codex_checkin()
        self.db.connect().execute("UPDATE dieter_codex_workers SET seen_at=?", (time.time() - 3600,))
        self.db._commit()
        self.assertFalse(self.b.codex_alive(1))
        build = self.start(self.report())["id"]
        self.b._set(build, model="codex", status="working", created_at=time.time())
        self.assertTrue(self.b.codex_alive(1))
        self.assertTrue(self.b.codex_status(1)["checked_in_recently"])

    def test_a_call_from_a_codex_build_is_a_heartbeat(self):
        self.b.codex_checkin({"worker_id": "test"})
        build = self.start(self.report())["id"]
        self.b._set(build, model="codex", status="working", claimed_by_worker="test")
        self.db.connect().execute("UPDATE dieter_codex_workers SET seen_at=?", (time.time() - 3600,))
        self.db._commit()
        self.b.update(build, status="working", worker_id="test")
        seen = self.db.connect().execute(
            "SELECT seen_at FROM dieter_codex_workers WHERE worker_id='test'").fetchone()["seen_at"]
        self.assertGreater(seen, time.time() - 5)

    def test_studio_129_terminal_callback_without_reply_closes_the_build(self):
        build = self.start(self.report())["id"]
        self.b.update(build, completed=True)
        self.assertEqual(self.b._row(build)["status"], "replied")

    def test_studio_119_real_codex_result_closes_the_build_row(self):
        build = self.start(self.report())["id"]
        self.b.update(build, status="replied")
        self.assertEqual(self.b._row(build)["status"], "replied")

    def test_studio_119_codex_work_preserves_worker_identity(self):
        self.assertIsNone(self.b.codex_work({"worker_id": "gpu-workstation", "gpu": True})["build"])
        workers = self.b._conn().execute(
            "SELECT worker_id FROM dieter_codex_workers ORDER BY worker_id").fetchall()
        self.assertEqual([row["worker_id"] for row in workers], ["gpu-workstation"])

    def test_studio_119_stale_duet_lane_falls_back_to_eligible_codex_worker(self):
        report = self.report()
        self.studio.set_builder_lane(report, lanes.CLAUDE_DUET)
        build = self.start(report)["id"]
        self.db.connect().execute(
            "UPDATE dieter_chat_builds SET duet_reserved_until=? WHERE id=?",
            (time.time() - 1, build))
        self.db._commit()

        claimed = self.b.codex_checkin(
            {"worker_id": "pc", "dieter_repo": True, "on_pc": True})

        self.assertEqual(claimed, build)
        row = self.b._row(build)
        self.assertEqual((row["status"], row["model"], row["builder_lane"], row["claimed_by_worker"]),
                         ("starting", lanes.CODEX, lanes.CODEX, "pc"))
        self.assertEqual(self.studio.builder_lane(report), "")

    def test_studio_119_fresh_duet_lane_is_not_taken_by_codex(self):
        report = self.report()
        self.studio.set_builder_lane(report, lanes.CLAUDE_DUET)
        build = self.start(report)["id"]

        with mock.patch.object(self.b, "_duet_credit_until", return_value=time.time() + 86400):
            self.assertIsNone(self.b.codex_checkin(
                {"worker_id": "pc", "dieter_repo": True, "on_pc": True}))
        self.assertEqual((self.b._row(build)["status"], self.b._row(build)["builder_lane"]),
                         ("queued", lanes.CLAUDE_DUET))

    def test_studio_149_capabilities_stay_with_each_worker_regardless_of_checkin_order(self):
        self.assertIsNone(self.b.codex_checkin(
            {"worker_id": "gpu", "dieter_repo": True, "gpu": True}))
        self.assertIsNone(self.b.codex_checkin(
            {"worker_id": "ordinary", "dieter_repo": True, "gpu": False}))
        build = self.start(self.report(["needs_gpu"]))["id"]
        self.assertIsNone(self.b.codex_checkin(
            {"worker_id": "ordinary", "dieter_repo": True, "gpu": False}))
        self.assertEqual(self.b.codex_checkin(
            {"worker_id": "gpu", "dieter_repo": True, "gpu": True}), build)
        self.assertEqual(self.b._row(build)["claimed_by_worker"], "gpu")

    def test_studio_149_heartbeat_refreshes_only_the_worker_that_owns_the_build(self):
        self.b.codex_checkin({"worker_id": "alpha", "dieter_repo": True})
        self.b.codex_checkin({"worker_id": "beta", "dieter_repo": True})
        build = self.start(self.report())
        self.b._set(build["id"], model="codex", status="working", claimed_by_worker="alpha")
        old = time.time() - 3600
        self.db.connect().execute("UPDATE dieter_codex_workers SET seen_at=?", (old,))
        self.db._commit()
        self.assertIsNone(self.b.update(build["id"], status="working", worker_id="beta"))
        self.assertEqual(self.b.update(build["id"], status="working", worker_id="alpha")["status"], "working")
        seen = {r["worker_id"]: r["seen_at"] for r in self.db.connect().execute(
            "SELECT worker_id, seen_at FROM dieter_codex_workers")}
        self.assertGreater(seen["alpha"], time.time() - 5)
        self.assertEqual(seen["beta"], old)

    def test_studio_149_offline_owner_does_not_stop_another_workers_build(self):
        first = self.start(self.report())["id"]
        second = self.start(self.report(), area="b")["id"]
        now = time.time()
        self.b._set(first, model="codex", status="working", claimed_by_worker="offline", updated_at=now - 1000)
        self.b._set(second, model="codex", status="working", claimed_by_worker="online", updated_at=now)
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at=? WHERE id=?", (now - 1000, first))
        self.db._commit()
        self.assertEqual(self.b.stop_unresponsive(1), [first])
        self.assertEqual(self.b._row(second)["status"], "working")

    # 4. empty runs
    def test_an_empty_run_is_not_repeated_until_something_changes(self):
        report = self.report()
        build = self.start(report)["id"]
        self.b.update(build, reply="There is nothing to build here.")
        row = self.b._row(build)
        self.assertEqual(row["outcome"], "nothing_to_build")
        self.assertFalse(self.b.report_eligible(report))
        self.db.connect().execute("UPDATE app_feedback_reports SET raw_feedback = 'new request text' WHERE id = ?", (report,))
        self.db._commit()
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at = ? WHERE id = ?", (time.time() - 7200, build))
        self.db._commit()
        self.assertTrue(self.b.report_eligible(report))

    def test_a_no_code_change_reply_is_treated_as_empty(self):
        report = self.report()
        build = self.start(report)["id"]
        self.b.update(build, reply=(
            "The full-day observation window has not elapsed yet. I made no code change. "
            "Leave the report in progress and check again tomorrow."
        ))
        row = self.b._row(build)
        self.assertEqual(row["outcome"], "nothing_to_build")
        self.assertTrue(row["nothing_built"])
        self.assertFalse(self.b.report_eligible(report))

    def test_studio_131_a_new_note_or_reopen_wakes_an_empty_report(self):
        report = self.report()
        build = self.start(report)["id"]
        self.b.update(build, reply="I have no access to the Dieter connector here.")
        self.assertEqual(self.b._row(build)["outcome"], "needs_live_data")
        self.b.remember_report_state(build)
        self.assertFalse(self.b.report_eligible(report))
        self.studio.set_status(report, "in_progress", "a note from a chat")
        self.assertTrue(self.b.report_eligible(report))

    def test_studio_131_stale_stop_and_ready_next_phase_stay_eligible(self):
        report = self.report()
        stopped = self.start(report)["id"]
        self.b._set(stopped, status="stopped")
        self.assertTrue(self.b.report_eligible(report))

        other = self.report()
        build = self.start(other)["id"]
        self.b.update(build, reply="I made no code change. The next phase is ready to start.")
        self.assertFalse(self.b._row(build)["nothing_built"])
        self.assertTrue(self.b.report_eligible(other))

    def worker_reply(self, **fields):
        """Run the worker's reply file through its real finish helper, stopping at the HTTP boundary."""
        script = Path(__file__).resolve().parents[1] / ".github/scripts/dieter_chat.py"
        spec = importlib.util.spec_from_file_location("dieter_chat", script)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        worker.REPLY_FILE = Path(self.tmp.name) / ".dieter-reply.json"
        worker.REPLY_FILE.write_text(json.dumps({"reply": "Saved work", "report_status": "in_progress", **fields}),
                                     encoding="utf-8")
        with mock.patch.dict(os.environ, {"DIETER_RUNNER_PROVIDER": "codex", "CLAUDE_OUTCOME": ""}), \
                mock.patch.object(worker, "merged_pull_request", return_value=None), \
                mock.patch.object(worker, "dieter") as send:
            worker.reply()
        send.assert_called_once()
        method, body, path = send.call_args.args
        self.assertEqual((method, path), ("POST", "/finish"))
        return body

    @contextmanager
    def local_worker_routes(self):
        """Exercise the real finish and chain gates, stopping before a follow-up starts."""
        with (
            mock.patch.object(routes, "builds", return_value=self.b),
            mock.patch.dict(routes._setup, db=self.db),
            mock.patch("apps.issues.routes.store", return_value=self.studio),
            mock.patch("core.notify.routes.store"), mock.patch("apps.issues.merges.sync"),
            mock.patch.object(routes, "sweep_idle"),
            mock.patch("apps.issues.routes.start_report", return_value={"started": True}) as start,
        ):
            yield start

    def worker_build(self, report):
        build = self.start(report)["id"]
        self.b._set(build, status="working", model="codex", builder_lane="codex",
                    claimed_by_worker="slot", lease_token="attempt", lease_until=10**12)
        return build

    def test_studio_493_only_explicit_agent_replies_chain_without_a_pull_request(self):
        for fields, expected in (({"next_owner": "agent"}, "agent"), ({"next_owner": "curtis"}, "curtis"),
                                 ({"next_owner": "external"}, "external"), ({}, ""), ({"next_owner": "unknown"}, "")):
            with self.subTest(fields=fields), self.local_worker_routes() as start:
                report = self.report()
                build = self.worker_build(report)
                body = self.worker_reply(**fields)
                self.assertEqual("next_owner" in body, "next_owner" in fields)
                result = routes.build_finish(build, body, "secret", "slot", "attempt")
                self.assertEqual(result, {"ok": True, "status": "replied"})
                self.assertEqual(self.b._row(build)["next_owner"], expected)
                routes.sweep_chain(1)  # A later sweep cannot start the same follow-up twice.
                if expected == "agent":
                    start.assert_called_once_with(report, chained=True)
                else:
                    start.assert_not_called()

    def test_studio_493_agent_reply_respects_report_dependencies(self):
        self.studio._conn()  # Create the Studio dependency table before the worker reports a blocker.
        blocker = self.report()
        report = self.report()
        build = self.worker_build(report)
        body = self.worker_reply(next_owner="agent", reply=f"Blocked on Studio #{blocker}.")
        with self.local_worker_routes() as start:
            result = routes.build_finish(build, body, "secret", "slot", "attempt")
            self.assertEqual(result["status"], "replied")
            self.assertEqual(self.b._row(build)["next_owner"], "agent")
            self.assertEqual(self.studio.report(report)["blocked_by"], [blocker])
            start.assert_not_called()

    def test_studio_493_agent_reply_waits_for_pending_approval(self):
        report = self.report()
        build = self.worker_build(report)
        self.studio.require_approvals(report, ["looks"])
        with self.local_worker_routes() as start:
            body = self.worker_reply(next_owner="agent")
            result = routes.build_finish(build, body, "secret", "slot", "attempt")
            self.assertEqual(result["status"], "replied")
            self.assertTrue(self.studio.report(report)["open_questions"])
            start.assert_not_called()

    def test_studio_493_agent_replies_stop_at_the_no_progress_limit(self):
        report = self.report()
        with self.local_worker_routes() as start:
            for _ in range(self.b.AGENT_NO_PROGRESS_CAP):
                build = self.worker_build(report)
                body = self.worker_reply(next_owner="agent")
                self.assertEqual(routes.build_finish(build, body, "secret", "slot", "attempt")["status"], "replied")
            self.assertEqual(start.call_count, self.b.AGENT_NO_PROGRESS_CAP - 1)
            self.assertTrue(self.b.chain_paused(report))

    def test_studio_493_stale_and_stopped_attempts_cannot_hand_off_work(self):
        build = self.worker_build(self.report())
        with self.local_worker_routes() as start:
            stale = self.worker_reply(next_owner="agent")
            rejected = routes.build_finish(build, stale, "secret", "slot", "old")
            self.assertEqual(rejected.status_code, 409)
            self.assertTrue(json.loads(rejected.body)["lost"])
            self.assertEqual(self.b._row(build)["status"], "working")
            self.assertFalse(self.b._row(build)["next_owner"])
            self.b._set(build, status="stopped")
            late = self.worker_reply(next_owner="agent")
            self.assertEqual(routes.build_finish(build, late, "secret", "slot", "attempt")["status"], "stopped")
            self.assertFalse(self.b._row(build)["next_owner"])
            start.assert_not_called()

    def test_studio_473_worker_reply_reaches_the_next_build(self):
        report = self.report()
        first = self.worker_build(report)
        phases = [{"key": "setup", "title": "Setup"}, {"key": "build", "title": "Build"},
                  {"key": "check", "title": "Check"}]
        body = self.worker_reply(plan_phases=phases, phases_completed=["setup", "build"], next_phase="check")
        with self.local_worker_routes():
            result = routes.build_finish(first, body, "secret", "slot", "attempt")
            self.assertEqual(result, {"ok": True, "status": "replied"})
            second = self.start(report)["id"]
            progress = routes.build_read(second, "secret")["plan_progress"]
        self.assertEqual([(p["phase_key"], p["title"]) for p in progress["phases"]],
                         [(p["key"], p["title"]) for p in phases])
        self.assertEqual([p["completed_build_id"] for p in progress["phases"]], [first, first, None])
        self.assertEqual(progress["next_phase"], "check")

    def test_studio_473_invalid_or_stopped_worker_reply_cannot_advance_the_plan(self):
        report = self.report()
        build = self.start(report)["id"]
        self.b._set(build, status="working", model="codex", builder_lane="codex")
        phases = [{"key": "one", "title": "One"}, {"key": "two", "title": "Two"}]
        self.assertEqual(self.b.record_phase_reply(build, phases, [], "one"), "")
        with mock.patch.object(routes, "builds", return_value=self.b):
            invalid = self.worker_reply(phases_completed=["two"], next_phase="one")
            rejected = routes.build_finish(build, invalid, "secret", "", "")
            self.assertEqual(rejected.status_code, 409)
            self.assertIn("order", json.loads(rejected.body)["error"])
            self.b._set(build, status="stopped")
            late = self.worker_reply(phases_completed=["one"], next_phase="two")
            self.assertEqual(routes.build_finish(build, late, "secret", "", "")["status"], "stopped")
        self.assertEqual(self.b.plan_progress(report)["next_phase"], "one")

    def test_studio_473_legacy_reply_and_explicit_plan_end_are_distinct(self):
        legacy = self.worker_reply()
        self.assertFalse({"plan_phases", "phases_completed", "next_phase"}.intersection(legacy))
        final = self.worker_reply(phases_completed=["check"], next_phase=None)
        self.assertNotIn("plan_phases", final)
        self.assertEqual(final["phases_completed"], ["check"])
        self.assertIsNone(final["next_phase"])

    def test_studio_139_two_plan_phases_complete_in_one_build(self):
        report = self.report()
        build = self.start(report)["id"]
        phases = [{"key": "intake", "title": "Shared intake"},
                  {"key": "runner", "title": "Runner continuation"},
                  {"key": "live", "title": "Live check"}]
        self.assertEqual(self.b.record_phase_reply(build, phases, ["intake", "runner"], "live"), "")
        progress = self.b.plan_progress(report)
        self.assertEqual((progress["completed"], progress["total"], progress["next_phase"]), (2, 3, "live"))
        ids = self.db.connect().execute(
            "SELECT DISTINCT completed_build_id FROM studio_build_phases WHERE completed_build_id IS NOT NULL"
        ).fetchall()
        self.assertEqual([row[0] for row in ids], [build])

    def test_studio_139_phase_progress_survives_a_stopped_build(self):
        report = self.report()
        first = self.start(report)["id"]
        phases = [{"key": "one", "title": "One"}, {"key": "two", "title": "Two"}]
        self.assertEqual(self.b.record_phase_reply(first, phases, ["one"], "two"), "")
        self.b._set(first, status="stopped")
        second = self.start(report, area="b")["id"]
        self.assertEqual(self.b.record_phase_reply(second, None, ["two"], None), "")
        self.assertEqual(self.b.plan_progress(report)["completed"], 2)

    def test_studio_139_rejects_unknown_or_out_of_order_phase(self):
        report = self.report()
        build = self.start(report)["id"]
        phases = [{"key": "one", "title": "One"}, {"key": "two", "title": "Two"}]
        self.assertIn("order", self.b.record_phase_reply(build, phases, ["two"], "one"))
        self.assertIn("unknown", self.b.record_phase_reply(build, None, ["missing"], "one"))
        self.assertEqual(self.b.plan_progress(report)["completed"], 0)

    def test_empty_runs_are_capped_at_two_an_hour(self):
        report = self.report()
        for _ in range(2):
            build = self.start(report, area=f"x{_}")["id"]
            self.b._set(build, status="replied", outcome="needs_curtis")
        self.db.connect().execute("UPDATE dieter_chat_builds SET report_state = 'old'")
        self.db._commit()
        self.assertFalse(self.b.report_eligible(report))

    def test_studio_138_build_notes_do_not_wake_an_empty_project(self):
        project = self.db.add_project("Project", "Made-up project")
        before = self.b.project_state(project)
        self.db.add_note(project, "Claude: Too early to recheck.", source_build_id=321)
        self.assertEqual(self.b.project_state(project), before)
        self.db.add_note(project, "A new note from outside the build")
        self.assertNotEqual(self.b.project_state(project), before)

    # 5. reports are never hard-deleted
    def test_deleting_a_report_is_soft_and_restorable(self):
        report = self.report()
        self.studio.delete(report, by="someone")
        self.assertIsNone(self.studio.report(report))
        self.assertEqual(self.studio.counts()["active"], 0)
        self.assertEqual(self.studio.deleted_info(report)["deleted_by"], "someone")
        self.assertEqual(len(self.db.connect().execute("SELECT id FROM app_feedback_reports").fetchall()), 1)
        self.studio.restore(report)
        self.assertIsNotNone(self.studio.report(report))


if __name__ == "__main__":
    unittest.main()
