"""Studio #126: hourly health checks catch live regressions before Curtis does."""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock
import time

from apps.issues import health, routes
from apps.issues import connector as issues_connector
from apps.issues import health_builds
from apps.issues import health_integrity
from apps.trainer import health as trainer_health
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

    def test_studio_126_hourly_runner_leases_skips_and_does_not_replay(self):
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

    def test_studio_133_diagnostic_reuses_one_incident_then_recovers(self):
        self.add_protected()
        first = health.run_diagnostic(self.store, "fake_fail", datetime(2026, 12, 9, 10))
        again = health.run_diagnostic(self.store, "fake_fail", datetime(2026, 12, 9, 10, 1))
        incident = first["check"]["incident_report"]
        self.assertEqual(again["check"]["incident_report"], incident)
        recovered = health.run_diagnostic(self.store, "fake_recover", datetime(2026, 12, 9, 10, 2))
        self.assertIsNone(recovered["check"]["incident_report"])
        self.assertEqual(self.store.report(incident)["status"], "done")

    def test_health_diagnostic_is_available_to_the_connector(self):
        schema = next(tool for tool in issues_connector.tools().list()
                      if tool["name"] == "studio_health_diagnostic")
        self.assertEqual(schema["inputSchema"]["properties"]["action"]["enum"],
                         ["run_all", "fake_fail", "fake_recover"])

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
                conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,report_id,idle) VALUES (1,1,'x','failed',?,?,?,1)", (now-offset, now-offset, report))
        conn.execute("UPDATE dieter_chat_builds SET pull_request=99 WHERE report_id=119")
        self.db._commit()
        result = health_builds.restart_loop(self.db, now)
        self.assertFalse(result.ok)
        self.assertIn('1 item', result.summary)

    def test_studio_138_restart_loop_names_empty_project_runs(self):
        self.build_stores(); now = time.time()
        conn = self.db.connect()
        for offset in range(3):
            conn.execute("INSERT INTO dieter_chat_builds "
                         "(chat_id,user_id,request,status,created_at,updated_at,project_id,idle) "
                         "VALUES (1,1,'x','replied',?,?,18,1)", (now-offset, now-offset))
        self.db._commit()
        result = health_builds.restart_loop(self.db, now)
        self.assertFalse(result.ok)
        self.assertIn("1 project", result.summary)

    def test_studio_244_restart_loop_waits_for_the_third_attempt_to_finish(self):
        builds, _ = self.build_stores(); now = time.time()
        project = self.db.add_project("A project")
        conn = self.db.connect()
        for offset in range(2):
            conn.execute("INSERT INTO dieter_chat_builds "
                         "(chat_id,user_id,request,status,created_at,updated_at,project_id,idle) "
                         "VALUES (1,1,'x','replied',?,?,?,1)", (now-offset, now-offset, project))
        conn.execute("INSERT INTO dieter_chat_builds "
                     "(chat_id,user_id,request,status,created_at,updated_at,project_id,idle) "
                     "VALUES (1,1,'x','working',?,?,?,1)", (now, now, project))
        self.db._commit()

        self.assertTrue(health_builds.restart_loop(self.db, now).ok)
        conn.execute("UPDATE dieter_chat_builds SET status='failed' WHERE project_id=? AND status='working'",
                     (project,))
        self.db._commit()
        self.assertFalse(health_builds.restart_loop(self.db, now).ok)

    def test_studio_162_restart_loop_does_not_count_queued_reservations(self):
        self.build_stores(); now = time.time()
        conn = self.db.connect()
        for offset in range(3):
            conn.execute("INSERT INTO dieter_chat_builds "
                         "(chat_id,user_id,request,status,created_at,updated_at,report_id,idle) "
                         "VALUES (1,1,'x','queued',?,?,162,1)", (now-offset, now-offset))
        self.db._commit()
        self.assertTrue(health_builds.restart_loop(self.db, now).ok)
        conn.execute("UPDATE dieter_chat_builds SET status='failed' WHERE report_id=162")
        self.db._commit()
        self.assertFalse(health_builds.restart_loop(self.db, now).ok)

    def test_studio_177_restart_loop_ignores_repeated_manual_starts(self):
        self.build_stores(); now = time.time()
        conn = self.db.connect()
        for offset in range(3):
            conn.execute("INSERT INTO dieter_chat_builds "
                         "(chat_id,user_id,request,status,created_at,updated_at,report_id,idle) "
                         "VALUES (1,1,'Start now','replied',?,?,177,0)", (now-offset, now-offset))
        self.db._commit()
        self.assertTrue(health_builds.restart_loop(self.db, now).ok)

    def test_codex_worker_identity_catches_offline_and_duplicates(self):
        builds, _ = self.build_stores(); now = time.time()
        conn = self.db.connect()
        conn.execute("INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,created_at,updated_at,model) VALUES (1,1,'x','working',?,?, 'codex')", (now, now))
        self.db._commit()
        self.assertFalse(health_builds.codex_worker(self.db, now).ok)
        conn.executemany("INSERT INTO dieter_codex_workers (worker_id, seen_at) VALUES (?,?)",
                         [('one', now), ('two', now)])
        self.db._commit()
        self.assertTrue(health_builds.codex_worker(self.db, now).ok)
        conn.execute("UPDATE dieter_chat_builds SET claimed_by_worker='missing'")
        self.db._commit()
        self.assertFalse(health_builds.codex_worker(self.db, now).ok)

    def test_service_worker_probe_requires_each_click_fallback(self):
        from core.notify.routes import SERVICE_WORKER
        self.assertTrue(health_integrity.service_worker_click(source=SERVICE_WORKER).ok)
        broken = SERVICE_WORKER.replace("c.navigate(target)", "c.focus()")
        self.assertFalse(health_integrity.service_worker_click(source=broken).ok)

    def test_studio_137_service_worker_probe_does_not_make_a_self_request(self):
        with mock.patch("core.connector.tools.site_url", side_effect=AssertionError("self-requested Dieter")):
            result = health_integrity.service_worker_click()
        self.assertTrue(result.ok)
        self.assertIn("Deployed click handler", result.summary)

    def test_studio_now_navigation_contract_has_selected_now_tab(self):
        good = '{{ ui.page_header("Now", tabs=(("Now", "/apps/issues/now"),), current="/apps/issues/now") }}'
        self.assertTrue(health_integrity.studio_now_navigation(html=good).ok)
        self.assertFalse(health_integrity.studio_now_navigation(html='<h1>Now</h1>').ok)

    def test_completed_todo_canary_closes_notification_and_cleans_only_its_rows(self):
        notify = NotifyStore(self.db)
        notify.post(1, "assistant", "todo:77:real", "Keep", kind="todo")
        result = health_integrity.completed_todo_notification(self.db, "health:completed-todo-notification:test")
        self.assertTrue(result.ok)
        self.assertIsNotNone(notify.item(1, "todo:77:real"))
        self.assertEqual(self.db.connect().execute(
            "SELECT count(*) FROM scheduler_items WHERE user_id = ?", (health_integrity.CANARY_USER_ID,)
        ).fetchone()[0], 0)

    def test_report_deletion_is_soft_and_hard_delete_is_audited(self):
        self.store._conn()  # installs the audit trigger as it does on first live Studio use
        report = self.db.add_app_feedback_report("Delete", "Assistant", "", "", "", "", "")
        self.assertTrue(self.db.delete_app_feedback_report(report))
        self.assertIsNotNone(self.db.connect().execute(
            "SELECT 1 FROM app_feedback_reports WHERE id = ?", (report,)).fetchone())
        self.assertTrue(health_integrity.studio_deletion_audit(self.db, "2000-01-01").ok)

        other = self.db.add_app_feedback_report("Bad delete", "Assistant", "", "", "", "", "")
        self.db.connect().execute("DELETE FROM app_feedback_reports WHERE id = ?", (other,))
        self.db._commit()
        self.assertFalse(health_integrity.studio_deletion_audit(self.db, "2000-01-01").ok)

    def test_studio_259_new_error_class_names_safe_location_and_exception_type(self):
        conn = self.db.connect()
        conn.execute("CREATE TABLE IF NOT EXISTS dieter_errors (id INTEGER PRIMARY KEY, at REAL, place TEXT, kind TEXT, message TEXT, code TEXT)")
        now = time.time()
        conn.execute("INSERT INTO dieter_errors (at,place,kind) VALUES (?,?,?)", (now - 7200, "tick", "ValueError"))
        conn.execute("INSERT INTO dieter_errors (at,place,kind) VALUES (?,?,?)", (now - 10, "tick", "ValueError"))
        self.db._commit()
        self.assertTrue(health_integrity.new_error_class(self.db, now).ok)
        conn.execute("INSERT INTO dieter_errors (at,place,kind) VALUES (?,?,?)", (now - 5, "now", "KeyError"))
        self.db._commit()
        result = health_integrity.new_error_class(self.db, now)
        self.assertFalse(result.ok)
        self.assertIn("now / KeyError", result.summary)

    def test_strava_canary_exercises_create_event_and_cleans_only_marked_rows(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts (source,external_id,user_id,title) "
                     "VALUES ('strava','real',1,'Keep')")
        self.db._commit()
        marker = f"{trainer_health.CANARY_PREFIX}test"
        self.assertTrue(trainer_health.strava_run_intake(self.db, marker).ok)
        self.assertIsNotNone(conn.execute("SELECT 1 FROM trainer_imported_workouts WHERE external_id='real'").fetchone())
        self.assertIsNone(conn.execute("SELECT 1 FROM trainer_imported_workouts WHERE external_id=?", (marker,)).fetchone())
        self.assertIsNone(conn.execute("SELECT 1 FROM tr_strava_events WHERE object_id=?", (marker,)).fetchone())
        self.assertIsNone(conn.execute("SELECT 1 FROM trainer_profiles WHERE user_id=?",
                                       (trainer_health.CANARY_USER_ID,)).fetchone())

    def test_strava_canary_rejects_real_user_collision(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO users (id,email,password_hash) VALUES (?, 'health@example.invalid', 'x')",
                     (trainer_health.CANARY_USER_ID,))
        self.db._commit()
        self.assertFalse(trainer_health.strava_run_intake(self.db).ok)


if __name__ == "__main__":
    unittest.main()
