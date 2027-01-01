"""Start now waits its turn, and a merged step starts the next one (docs/answer_restarts_plan.md, step 5)."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.chat import builds as chat_builds
from core.chat.store import ChatStore
from database import Database, reset_current_user_id, set_current_user_id


class ChainingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.dispatched, self.states = [], {}
        self.builds = chat_builds.Builds(self.db, self.chats, dispatch=self.dispatched.append,
                                         pr_state=lambda work: self.states.get(work["pull_request"], "open"))

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report_build(self, report_id, area="", rank=1, chained=False):
        chat = self.chats.create(f"Report {report_id}")["id"]
        return self.builds.start(chat, "work", report_id=report_id, area=area, rank=rank, chained=chained)

    def test_overlapping_start_retries_and_notes_keep_one_start_per_build(self):
        rid = self.db.add_app_feedback_report("Test", "Studio", "", "", "", "", "Test")
        ready = threading.Barrier(6, timeout=10)

        def append(i):
            ready.wait()
            if i < 3:
                return self.db.append_app_feedback_report_action(rid, "note", str(i))
            return self.db.append_app_feedback_report_action(
                rid, "claude_started", "Started", {"chat_id": 7, "build_id": 10 if i < 5 else 11})

        # A different request has opened a transaction on the app connection.
        self.db.conn.execute("BEGIN")
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertTrue(all(pool.map(append, range(6))))
        self.assertTrue(self.db.conn.in_transaction)
        self.db.conn.rollback()
        history = json.loads(self.db.conn.execute(
            "SELECT audit_action_history_json FROM app_feedback_reports WHERE id=?", (rid,)).fetchone()[0])
        self.assertCountEqual([e["summary"] for e in history if e["action"] == "note"], ["0", "1", "2"])
        self.assertCountEqual([e["details"]["build_id"] for e in history if e["action"] == "claude_started"],
                              ["10", "11"])

    def test_fourth_report_build_waits_then_starts_when_one_ends(self):
        first = [self.report_build(n, area=f"A{n}") for n in (1, 2, 3)]
        fourth = self.report_build(4, area="A4")
        self.assertEqual((fourth["status"], len(self.dispatched)), ("queued", 3))
        self.builds.update(first[0]["id"], reply="Done.")
        self.assertEqual(self.builds._row(fourth["id"])["status"], "starting")
        self.assertEqual(len(self.dispatched), 4)

    def test_queue_goes_by_priority(self):
        for n in (1, 2, 3):
            self.report_build(n, area=f"A{n}")
        low = self.report_build(4, area="A4", rank=2)
        high = self.report_build(5, area="A5", rank=0)
        self.builds.update(self.dispatched[0], reply="Done.")
        self.assertEqual(self.builds._row(high["id"])["status"], "starting")
        self.assertEqual(self.builds._row(low["id"])["status"], "queued")

    def test_never_two_on_the_same_area(self):
        self.report_build(1, area="Assistant")
        second = self.report_build(2, area="Assistant")
        self.assertEqual(second["status"], "queued")
        self.builds.update(self.dispatched[0], reply="Done.")
        self.assertEqual(self.builds._row(second["id"])["status"], "starting")

    def test_merged_step_chains_once_and_closed_or_open_does_not(self):
        build = self.report_build(7)
        self.builds.update(build["id"], reply="Done.", pull_request=50)
        started = []
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 0)  # open
        self.states[50] = "merged"
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 1)
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 0)  # once
        self.assertEqual(started, [7])
        other = self.report_build(8)
        self.builds.update(other["id"], reply="Done.", pull_request=51)
        self.states[51] = "closed"
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 0)

    def test_a_step_that_merged_itself_still_chains_without_asking_him_to_merge(self):
        build = self.report_build(12)
        ready = []
        self.builds.update(build["id"], reply="Merged, going live.", pull_request=None, merged_pull_request=70,
                           title="Step 1", post_ready=lambda *a: ready.append(a))
        self.assertEqual(self.builds._row(build["id"])["pull_request"], 70)
        self.assertEqual(ready, [])  # already merged: nothing for his For you list
        self.states[70] = "merged"
        started = []
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 1)
        self.assertEqual(started, [12])

    def test_a_failed_run_ignores_a_merged_pull_request(self):
        build = self.report_build(13)
        self.builds.update(build["id"], status="failed", reply="Broke.", merged_pull_request=71)
        self.assertIsNone(self.builds._row(build["id"])["pull_request"])

    def test_explicit_agent_owner_chains_without_a_pull_request(self):
        build = self.report_build(14)
        self.builds.update(build["id"], reply="Instrumentation is next.", next_owner="agent")
        started = []
        self.assertEqual(self.builds.chain_sweep(1, lambda row: started.append(row["report_id"]) or True), 1)
        self.assertEqual(started, [14])
        self.assertEqual(self.builds.chain_sweep(1, lambda row: True), 0)

    def test_curtis_and_external_owners_do_not_chain(self):
        for report_id, owner in ((15, "curtis"), (16, "external")):
            build = self.report_build(report_id)
            self.builds.update(build["id"], reply="Someone else owns the next step.", next_owner=owner)
        self.assertEqual(self.builds.chain_sweep(1, lambda row: True), 0)

    def test_agent_followups_stop_after_three_replies_without_progress(self):
        for _ in range(self.builds.AGENT_NO_PROGRESS_CAP):
            build = self.report_build(17, chained=True)
            self.builds.update(build["id"], reply="More agent work remains.", next_owner="agent")
            self.builds._set(build["id"], chain_done=1)
        candidate = self.builds._latest_for("report_id", 17)
        self.builds._set(candidate["id"], chain_done=0)
        paused = []
        self.assertEqual(self.builds.chain_sweep(1, lambda row: True, paused.append), 0)
        self.assertEqual(paused[0]["report_id"], 17)
        self.assertIn("without a pull request", self.builds.chain_pause_reason(17))

    def test_a_pull_request_resets_the_no_progress_streak(self):
        for _ in range(2):
            build = self.report_build(18, chained=True)
            self.builds.update(build["id"], reply="More agent work remains.", next_owner="agent")
            self.builds._set(build["id"], chain_done=1)
        progress = self.report_build(18, chained=True)
        self.builds.update(progress["id"], reply="Shipped a step.", pull_request=80, next_owner="agent")
        self.states[80] = "merged"
        self.assertFalse(self.builds.chain_paused(18))

    def test_failed_build_and_daily_limit_stop_the_chain(self):
        failed = self.report_build(9)
        self.builds.update(failed["id"], status="failed", reply="Broke.", pull_request=60)
        self.states[60] = "merged"
        started = []
        self.assertEqual(self.builds.chain_sweep(1, started.append), 0)
        for _ in range(chat_builds.Builds.CHAIN_PER_DAY):
            b = self.report_build(10, chained=True)
            self.builds.update(b["id"], reply="Done.")
        self.assertTrue(self.builds.chain_paused(10))
        self.assertFalse(self.builds.chain_paused(11))


class StartNowRulesTests(unittest.TestCase):
    def test_blocked_report_is_refused(self):
        from apps.issues import routes

        report = {"id": 5, "status": "open", "blocked_by": [3], "history": [], "status_label": "New"}
        with mock.patch.object(routes, "store") as store, mock.patch("core.chat.builds.ready", return_value=[]):
            store.return_value.report.return_value = report
            result = routes.start_report(5)
        self.assertFalse(result["started"])
        self.assertIn("#3", result["say"])

    def test_chain_next_skips_a_report_with_a_question(self):
        from apps.issues import routes

        with mock.patch.object(routes, "store") as store:
            store.return_value.report.return_value = {"status": "waiting", "blocked_by": [], "open_questions": 1}
            self.assertFalse(routes.chain_next(5))
            store.return_value.report.return_value = {"status": "in_progress", "blocked_by": [], "open_questions": 1}
            self.assertFalse(routes.chain_next(5))


if __name__ == "__main__":
    unittest.main()


class HourlyTickAndStartNextTests(unittest.TestCase):
    def test_the_hourly_tick_sweeps_chains(self):
        import api
        from core.notify.store import ticks

        self.assertIn("chain", [app for app, _ in ticks()])
        with mock.patch("core.chat.builds.ready", return_value=[]), \
                mock.patch("core.chat.routes.sweep_chain") as sweep:
            api._tick_chain(7)
        sweep.assert_called_once_with(7)

    def test_start_next_takes_the_first_by_priority_and_queue_all_takes_every_one(self):
        from apps.issues import routes

        reports = [{"id": 5, "priority": "normal", "status": "open", "blocked_by": []},
                   {"id": 9, "priority": "high", "status": "open", "blocked_by": []},
                   {"id": 2, "priority": "normal", "status": "open", "blocked_by": [1]}]
        fake = mock.Mock()
        fake.reports.return_value = reports
        with mock.patch.object(routes, "store", return_value=fake), \
                mock.patch.object(routes, "claude_state", return_value={"build": None}), \
                mock.patch.object(routes, "start_report", return_value={"started": True}) as start:
            self.assertEqual(routes.start_ready(), 1)
            self.assertEqual([c.args[0] for c in start.call_args_list], [9])
            start.reset_mock()
            self.assertEqual(routes.start_ready(everything=True), 2)
            self.assertEqual([c.args[0] for c in start.call_args_list], [9, 5])
