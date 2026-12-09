"""Studio #126: hourly health checks catch live regressions before Curtis does."""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import time

from apps.issues import health, routes
from apps.issues import health_builds
from apps.issues.health import Check, ProbeResult
from apps.issues.store import StudioStore
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id


class HealthCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "health.db"))
        self.db.init()
        self.store = StudioStore(self.db)
        self.user_token = set_current_user_id(1)
        self.calls = []

    def tearDown(self):
        reset_current_user_id(self.user_token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def check(self, key="fake", report=126, result=None):
        def probe():
            self.calls.append(key)
            return result or ProbeResult(True, "The path worked")
        return Check(key, "Fake path", report, probe)

    def add_protected(self, number=126):
        report_id = self.db.add_app_feedback_report("Protected", "Assistant", "", "", "", "", "")
        self.db.connect().execute("UPDATE app_feedback_reports SET id = ? WHERE id = ?", (number, report_id))
        self.db._commit()

    def test_hourly_runner_leases_skips_and_does_not_replay(self):
        check = self.check()
        health.set_enabled(self.store, check.key, True, (check,))
        now = datetime(2026, 12, 9, 10)
        self.assertEqual(health.run_due_checks(self.store, (check,), now), [("fake", True)])
        self.assertEqual(health.run_due_checks(self.store, (check,), now + timedelta(minutes=59)), [])
        self.assertEqual(health.run_due_checks(self.store, (check,), now + timedelta(hours=4)), [("fake", True)])
        self.assertEqual(len(self.calls), 2)
        health.set_enabled(self.store, check.key, False, (check,))
        self.assertEqual(health.run_due_checks(self.store, (check,), now + timedelta(hours=8)), [])

    def test_a_lease_prevents_an_overlapping_run(self):
        check = self.check()
        health.set_enabled(self.store, check.key, True, (check,))
        self.store._conn().execute("UPDATE studio_health_checks SET lease_until = '2026-12-09 10:05:00'")
        self.store._commit()
        self.assertEqual(health.run_due_checks(self.store, (check,), datetime(2026, 12, 9, 10)), [])

    def test_failure_deduplicates_then_recovery_closes_and_later_failure_is_new(self):
        self.add_protected()
        failing = self.check(result=ProbeResult(False, "Expected row was missing"))
        health.set_enabled(self.store, "fake", True, (failing,))
        start = datetime(2026, 12, 9, 10)
        health.run_due_checks(self.store, (failing,), start)
        first = health.status(self.store, (failing,), start)["checks"][0]["incident_report"]
        self.assertIsNotNone(first)
        health.run_due_checks(self.store, (failing,), start + timedelta(hours=1))
        self.assertEqual(health.status(self.store, (failing,), start)["checks"][0]["incident_report"], first)
        self.assertTrue(self.store.regression(first)["regression"])
        self.assertEqual(self.store.regression(first)["caused_by_report"], 126)

        passing = self.check(result=ProbeResult(True, "Expected row exists"))
        health.run_due_checks(self.store, (passing,), start + timedelta(hours=2))
        self.assertEqual(self.store.report(first)["status"], "done")
        health.run_due_checks(self.store, (failing,), start + timedelta(hours=3))
        second = health.status(self.store, (failing,), start)["checks"][0]["incident_report"]
        self.assertNotEqual(first, second)

    def test_one_probe_error_does_not_stop_the_next(self):
        def broken():
            raise RuntimeError("private detail must not escape")
        checks = (Check("bad", "Bad", 100, broken), self.check("good", 101))
        for check in checks:
            health.set_enabled(self.store, check.key, True, checks)
        result = health.run_due_checks(self.store, checks, datetime(2026, 12, 9, 10))
        self.assertEqual(result, [("bad", False), ("good", True)])
        detail = health.status(self.store, checks)["checks"][0]["detail"]
        self.assertEqual(detail, "Probe error: RuntimeError")

    def test_disabling_preserves_incident_and_reenable_is_due(self):
        self.add_protected()
        check = self.check(result=ProbeResult(False, "Missing"))
        health.set_enabled(self.store, check.key, True, (check,))
        health.run_due_checks(self.store, (check,), datetime(2026, 12, 9, 10))
        incident = health.status(self.store, (check,))["checks"][0]["incident_report"]
        health.set_enabled(self.store, check.key, False, (check,))
        self.assertEqual(health.status(self.store, (check,))["checks"][0]["incident_report"], incident)
        health.set_enabled(self.store, check.key, True, (check,))
        self.assertEqual(health.run_due_checks(self.store, (check,), datetime(2026, 12, 9, 10, 1)), [("fake", False)])

    def test_now_renders_all_states_and_weekly_count(self):
        checks = (self.check("ok", 1), self.check("off", 2))
        health.set_enabled(self.store, "ok", True, checks)
        health.run_due_checks(self.store, checks, datetime(2026, 12, 9, 10))
        data = health.status(self.store, checks, datetime(2026, 12, 9, 10))
        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        html = routes.render("studio_now.html", request, title="Now", health=data, regressions=None,
            now={"running": [], "ready": [], "needs": [], "done": [], "pulls": []}, builds_ready=True,
            current="/apps/issues/now", stuck=[], always_on={"on": True, "paused": "", "background_preference": "codex"}).body.decode()
        for text in ("Health", "Fake path", "OK", "Off", "0 breakages caught"):
            self.assertIn(text, html)

    def build_stores(self):
        builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        builds._conn()
        notify = NotifyStore(self.db)
        notify._conn()
        return builds, notify

    def test_held_callback_requires_notification_in_same_live_state(self):
        builds, notify = self.build_stores()
        chat = ChatStore(self.db).create("Health")['id']
        build = builds.start(chat, "check", report_id=114)
        builds.update(build['id'], status='replied', pull_request=7, reply='Done')
        class Response:
            status_code = 200
            def json(self): return {'number': 7, 'state': 'open', 'labels': [{'name': 'hold'}]}
        request = lambda *args, **kwargs: Response()
        self.assertFalse(health_builds.held_callback(self.db, request).ok)
        notify.post(1, 'studio', 'merge:7', 'Held', kind='merge')
        self.assertTrue(health_builds.held_callback(self.db, request).ok)

    def test_closed_or_conflicted_pr_notification_fails(self):
        _, notify = self.build_stores()
        notify.post(1, 'studio', 'merge:8', 'Merge', kind='merge')
        class Response:
            status_code = 200
            def json(self): return {'number': 8, 'state': 'closed', 'merged': False}
        self.assertFalse(health_builds.closed_pr_cleanup(self.db, lambda *a, **k: Response()).ok)

    def test_restart_loop_allows_recorded_work_but_catches_empty_restarts(self):
        builds, _ = self.build_stores(); now = time.time()
        conn = self.db.connect()
        for report in (118, 119):
            for offset in range(3):
                conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,report_id) VALUES (1,1,'x','failed',?,?,?)", (now-offset, now-offset, report))
        conn.execute("UPDATE dieter_chat_builds SET pull_request=99 WHERE report_id=119")
        self.db._commit()
        result = health_builds.restart_loop(self.db, now)
        self.assertFalse(result.ok)
        self.assertIn('1 item', result.summary)

    def test_codex_worker_identity_catches_offline_and_duplicates(self):
        builds, _ = self.build_stores(); now = time.time()
        conn = self.db.connect()
        conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,model) VALUES (1,1,'x','working',?,?, 'codex')", (now, now))
        self.db._commit()
        self.assertFalse(health_builds.codex_worker(self.db, now).ok)
        conn.executemany("INSERT INTO dieter_codex_workers VALUES (?,?)", [('one', now), ('two', now)])
        self.db._commit()
        self.assertFalse(health_builds.codex_worker(self.db, now).ok)


if __name__ == "__main__":
    unittest.main()
