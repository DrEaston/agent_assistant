"""Studio #126: hourly health checks catch live regressions before Curtis does."""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from apps.issues import health, routes
from apps.issues.health import Check, ProbeResult
from apps.issues.store import StudioStore
from database import Database


class HealthCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "health.db"))
        self.db.init()
        self.store = StudioStore(self.db)
        self.calls = []

    def tearDown(self):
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


if __name__ == "__main__":
    unittest.main()
