"""Studio #447. Real Lab, Studio and build tables, no network or local experiments."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from apps.issues import merges, routes as studio_routes
from apps.issues.lab_fixes import LabFixes
from core.chat import routes
from core.chat.builds import Builds
from core.chat.lab_crash import read_crash
from core.chat.lab_store import LabStore
from core.notify import routes as notify_routes
from database import Database
from scripts.lab_runner import LabRunner


SHA = "a" * 40


class LabFixTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.db.init()
        self.conn = Builds(self.db, None)._conn()
        self.addCleanup(self.conn.close)
        self.conn.executemany("INSERT INTO users(id,email,password_hash,role) VALUES (?,?,?,?)",
                              [(1, "a@example.test", "", "admin"), (2, "b@example.test", "", "admin")])
        self.db._commit()
        self.now = 1000
        self.fixes = LabFixes(self.db)
        self.studio = self.fixes.studio
        self.lab = LabStore(self.db, lambda: self.now, fixes=self.fixes)
        self.cid = self.start()

    def start(self, owner=1):
        return self.lab.start_campaign(owner, "kiwi_autonomous_ladder", cooldown_seconds=0)["campaign_id"]

    def fail(self, cause="missing", owner=1):
        event = dict(self.lab.directive(owner)["start"], state="failed", note=cause, stage="secret/path")
        self.assertTrue(self.lab.report(owner, event))
        self.assertFalse(self.lab.report(owner, event))
        return self.lab.recent(owner)[0]

    def merged(self, report, created=1001):
        self.studio.set_status(report, "done")
        self.conn.execute("INSERT INTO dieter_chat_builds(chat_id,user_id,report_id,status,created_at,"
                          "github_pr,github_pr_state,github_merge_sha) VALUES (1,1,?,'done',?,42,'merged',?)",
                          (report, created, SHA))
        self.db._commit()

    def refresh(self, live=True):
        with patch.object(merges, "github_evidence", return_value=live) as evidence:
            self.fixes.refresh(1)
            return evidence

    def test_crash_log_survives_both_restarts_without_sending_local_data(self):
        job = self.lab.directive(1)["start"]
        with tempfile.TemporaryDirectory() as root:
            runner = LabRunner(state_dir=root, popen=Mock())
            runner.cases = ""
            runner.step({"start": job})
            folder = Path(root) / runner.saved["checkpoint"]
            log = (r'''private-example
Traceback (most recent call last):
  File "C:\private-user\ask_deeter_bakeoff\train_qlora_router.py", line 42, in train
    load("private-weights")
''' + ''.join(f'  File "/private-home/lib/model.py", line {i}, in load\n' for i in range(1, 8))
                   + '''  File "/private-home/lib/_versions.py", line 19, in resolve
    raise ValueError(private_value)
ValueError: kernels-community/rotary v2 missing offline in /private-home/cache
private-example
''')
            (folder / "epochs.log").write_text(log, encoding="utf8")
            (folder / "exit.json").write_text("1")
            recovered = LabRunner(state_dir=root)
            recovered.step({"recover": job})
            events = LabRunner(state_dir=root).take()
            self.assertEqual(events, recovered.take())
        self.assertNotIn("private", str(events))
        self.assertEqual(5, len(events[0]["crash"]["frames"]))
        with patch.object(self.fixes, "record", side_effect=OSError):
            self.assertTrue(self.lab.report(1, events[0]))
        self.assertNotIn("pending_crash", self.lab.recent(1)[0])
        restarted = LabStore(self.db, lambda: self.now, fixes=LabFixes(self.db))
        restarted.directive(1)
        report = self.studio.report(restarted.recent(1)[0]["fix_report_id"])
        for part in ("Exit code 1", "ValueError: kernels-community/rotary v2 unavailable offline",
                     "train_qlora_router.py:42", "_versions.py:19"):
            self.assertIn(part, report["raw_feedback"])
        for value in ("private-user", "private-home", "private-weights", "private-example", "private_value"):
            self.assertNotIn(value, report["raw_feedback"])
        self.assertIsNone(self.conn.execute("SELECT pending_crash FROM lab_runs").fetchone()[0])

    def test_missing_log_and_chained_exception_with_no_publishable_frame(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "epochs.log"
            self.assertEqual({"exit": -1}, read_crash(path, -1))
            path.write_text('Traceback (most recent call last):\n  File "first.py", line 1\n'
                            'ValueError: private\nTraceback (most recent call last):\n'
                            '  File "<string>", line 10\nException: Permission denied: /private/data\n')
            self.assertEqual({"exit": 1, "exception": "Exception", "message": "Permission denied"},
                             read_crash(path, 1))

    def test_retry_filters_untrusted_diagnostics_before_adding_to_existing_report(self):
        report = self.fail("crashed")["fix_report_id"]
        self.merged(report)
        self.refresh()
        crash = {"exit": 7, "exception": "RuntimeError", "message": "secret training example",
                 "frames": [{"file": "secret/data.py", "line": 8}, {"file": "test.py", "line": 9,
                                                                    "source": "secret"}]}
        event = dict(self.lab.directive(1)["start"], state="failed", note="crashed", crash=crash)
        self.assertTrue(self.lab.report(1, event))
        history = str(self.studio.report(report)["history"])
        self.assertIn("Exit code 7. RuntimeError: [message redacted]. Traceback: test.py:9", history)
        self.assertNotIn("secret", history)

    def test_clock_without_push_retries_failed_build_after_late_merge_and_deploy(self):
        from api import notify_store

        self.now = time.time() - 3600
        failed = self.fail("crashed")
        report = failed["fix_report_id"]
        build = self.conn.execute(
            "INSERT INTO dieter_chat_builds(chat_id,user_id,report_id,status,created_at) "
            "VALUES (1,1,?,'working',?)", (report, self.now + 1)).lastrowid
        pull = dict(number=42, branch=f"chat-{build}-repair", state="merged", merge_sha=SHA)
        # The worker reports failure after merge. Studio learns of the PR on a later poll.
        self.conn.execute("UPDATE dieter_chat_builds SET status='failed' WHERE id=?", (build,))
        self.db._commit()
        self.studio.set_status(report, "done")
        clocks = [(name, fn) for name, fn in notify_store.clock_ticks() if name == "lab-fixes"]
        with (patch.dict(studio_routes._state, db=self.db, store=self.studio),
              patch.dict(notify_routes._state),
              patch.object(notify_routes, "clock_ticks", return_value=clocks),
              patch.object(routes, "builds", return_value=Builds(self.db, None)),
              patch("core.chat.builds.all_pull_requests", side_effect=[[], [pull], [pull]]) as pulls,
              patch.object(merges, "github_evidence", side_effect=[False, True]) as evidence):
            notify_routes.configure(self.db)
            self.assertEqual(0, notify_routes.run_tick()["people"])
            evidence.assert_not_called()
            self.assertEqual({}, self.lab.directive(1))
            notify_routes.run_tick()
            evidence.assert_called_once_with("deploy", self.now, merge_sha=SHA)
            self.assertEqual({}, self.lab.directive(1))
            notify_routes.run_tick()
            self.assertEqual(1, len(self.lab.recent(1)))  # Only Lab can queue the retry.
            retry = self.lab.directive(1)["start"]
            self.assertEqual((self.cid, failed["recipe"]), (retry["campaign"], retry["recipe"]))
            self.assertNotEqual(failed["id"], retry["run"])
            notify_routes.run_tick()
            self.assertEqual(3, pulls.call_count)
            self.assertEqual(2, evidence.call_count)
            self.assertEqual(retry, self.lab.directive(1)["start"])
            self.assertEqual(2, len(self.lab.recent(1)))

    def test_missing_dedup_across_campaigns_live_retry_once_after_restart(self):
        first = self.fail()
        report = first["fix_report_id"]
        self.assertTrue(report)
        self.assertIn(f"#{report}", self.lab.active_campaigns(1)[0]["blocker"])
        self.assertEqual({}, self.lab.directive(1))
        self.lab.stop_campaign(1, self.cid)
        cid = self.start()
        second = self.fail()
        self.assertEqual(report, second["fix_report_id"])
        self.assertEqual(1, len(self.studio.reports()))
        detail = self.studio.report(report)
        self.assertIn(second["id"], str(detail["history"]))
        self.assertNotIn("secret/path", str(detail))
        self.refresh().assert_not_called()
        self.merged(report)
        self.refresh(False).assert_called_once_with("deploy", self.now, merge_sha=SHA)
        self.assertEqual({}, self.lab.directive(1))
        self.refresh()
        restarted = LabStore(self.db, lambda: self.now, fixes=LabFixes(self.db))
        self.assertEqual({}, restarted.directive(1, capable=False))
        with ThreadPoolExecutor(3) as pool:
            jobs = list(pool.map(restarted.directive, [1] * 5))
        self.assertEqual([jobs[0]] * 5, jobs)
        retry = jobs[0]["start"]
        self.assertEqual((cid, second["recipe"]), (retry["campaign"], retry["recipe"]))
        self.assertNotEqual(second["id"], retry["run"])
        self.assertFalse(restarted.report(1, dict(retry, run=second["id"], state="completed")))
        self.assertTrue(restarted.report(1, dict(retry, state="completed")))
        self.assertEqual([], restarted.active_campaigns(1)[0]["failed"])
        self.assertEqual("ask_gpu_bakeoff", restarted.directive(1)["start"]["recipe"])
        self.assertEqual(4, len(restarted.recent(1)))

    def test_second_crash_stops_and_adds_evidence_even_to_done_report(self):
        report = self.fail("crashed")["fix_report_id"]
        self.merged(report)
        self.refresh()
        retry = self.fail("crashed")
        self.assertEqual(report, retry["fix_report_id"])
        self.assertIn(retry["id"], str(self.studio.report(report)["history"]))
        self.assertEqual(1, len(self.studio.reports("all")))
        self.assertEqual("stopped", self.lab.campaigns(1)[0]["state"])
        self.assertEqual([1], self.lab.campaigns(1)[0]["failed"])
        self.refresh().assert_not_called()
        self.assertEqual({}, self.lab.directive(1))

    def test_kiwi_matches_specific_failures_on_existing_report(self):
        self.conn.execute("INSERT INTO app_feedback_reports(id,user_id,title,raw_feedback,status) "
                          "VALUES (446,1,'Fix three Kiwi failures','setup','in_progress')")
        self.db._commit()
        for index, cause in ((1, "crashed"), (2, "missing"), (3, "missing")):
            for _ in range(index):
                self.lab.report(1, dict(self.lab.directive(1)["start"], state="completed"))
            self.assertEqual(446, self.fail(cause)["fix_report_id"])
            self.lab.stop_campaign(1, self.cid)
            self.cid = self.start()
        self.assertEqual(3, len(self.studio.report(446)["history"]))
        self.lab.report(1, dict(self.lab.directive(1)["start"], state="completed"))
        self.assertNotEqual(446, self.fail("missing")["fix_report_id"])

    def test_existing_manual_report_receives_evidence_while_building(self):
        self.conn.execute("INSERT INTO app_feedback_reports(id,user_id,title,raw_feedback,status) "
                          "VALUES (84,1,'Missing setup for ask_cpu_floor','Repair Lab setup','in_progress')")
        self.conn.execute("INSERT INTO dieter_chat_builds(chat_id,user_id,report_id,status,created_at) "
                          "VALUES (1,1,84,'working',900)")
        self.db._commit()
        run = self.fail()
        self.assertEqual(84, run["fix_report_id"])
        self.assertEqual(1, len(self.studio.reports()))
        self.assertIn(run["id"], self.conn.execute(
            "SELECT note FROM studio_deferred_notes WHERE report_id=84").fetchone()[0])
        self.conn.execute("UPDATE dieter_chat_builds SET status='replied',github_pr=42,"
                          "github_pr_state='merged',github_merge_sha=? WHERE report_id=84", (SHA,))
        self.db._commit()
        self.studio.set_status(84, "done")
        with patch.object(merges, "pull", return_value={"merged_at": "1970-01-01T00:20:00Z",
                                                       "merge_commit_sha": SHA}):
            self.refresh().assert_called_once()
        self.assertEqual("ask_cpu_floor", self.lab.directive(1)["start"]["recipe"])

    def test_owner_cause_pause_stop_and_approval_gates(self):
        first = self.fail()["fix_report_id"]
        self.start(2)
        self.assertNotEqual(first, self.fail(owner=2)["fix_report_id"])
        self.lab.stop_campaign(1, self.cid)
        self.cid = self.start()
        report = self.fail("crashed")["fix_report_id"]
        self.assertNotEqual(first, report)
        self.lab.pause_campaign(1, self.cid)
        self.merged(report)
        self.refresh()
        self.assertEqual({}, self.lab.directive(1))
        self.lab.resume_campaign(1, self.cid)
        self.conn.execute("INSERT INTO studio_approval_requirements(report_id,approval_class) VALUES (?,'money')",
                          (report,))
        self.db._commit()
        self.assertEqual({}, self.lab.directive(1))
        self.lab.stop_campaign(1, self.cid)
        self.assertEqual({}, self.lab.directive(1))

    def test_download_question_and_old_merge_do_not_release(self):
        report = self.fail()["fix_report_id"]
        self.merged(report, created=900)
        with patch.object(merges, "pull", return_value={"merged_at": "1970-01-01T00:10:00Z",
                                                       "merge_commit_sha": SHA}):
            self.refresh().assert_not_called()
        self.conn.execute("INSERT INTO studio_questions(report_id,question) VALUES (?,'Download weights?')", (report,))
        self.db._commit()
        with patch.object(merges, "pull") as pull:
            self.refresh().assert_not_called()
            pull.assert_not_called()
        self.assertEqual({}, self.lab.directive(1))

    def test_lost_ack_reuses_report_and_paired_checkin_is_wired(self):
        record = self.fixes.record

        def lost(run):
            record(run)
            raise OSError()

        with patch.object(self.fixes, "record", lost):
            self.assertIsNone(self.fail()["fix_report_id"])
        with (patch.dict(routes._setup, db=self.db), patch.dict(routes._lab),
              patch.object(routes, "_ask_companion_lanes", return_value="paired")):
            exchange = routes._lab_exchange({"user_id": 1, "worker_id": "paired"}, {"lab_version": 2})
            self.assertNotIn("start", exchange["lab"])
        self.assertTrue(self.lab.recent(1)[0]["fix_report_id"])
        self.assertEqual(1, len(self.studio.reports()))
        self.assertEqual([], self.studio.reports()[0]["history"])

    def test_deployment_needs_linked_sha_or_proven_descendant(self):
        run = dict(head_branch="main", conclusion="success", created_at="2026-01-01T00:00:00Z", head_sha=SHA)
        response = Mock(status_code=200)
        response.json.return_value = {"workflow_runs": [run]}
        request = Mock(return_value=response)
        self.assertTrue(merges.github_evidence("deploy", 1000, request=request, merge_sha=SHA))
        run["head_sha"] = "b" * 40
        compare = Mock(status_code=200)
        for status in ("behind", "diverged", "ahead"):
            compare.json.return_value = {"status": status}
            request.side_effect = [response, compare]
            self.assertEqual(status == "ahead", merges.github_evidence("deploy", 1000, request=request, merge_sha=SHA))
