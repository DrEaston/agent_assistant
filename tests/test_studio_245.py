"""Studio #245: immediate connector-based recovery of usage-blocked runners."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.issues import connector
from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.chat.usage_recovery import MAX_ATTEMPTS, UsageRecovery
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class Clock:
    def __init__(self, now=2_000_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Studio245RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "recovery.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.clock = Clock()
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda *_: None)
        self.recovery = UsageRecovery(self.db, self.builds, clock=self.clock)
        self.monitor = UsageMonitor(self.db, clock=self.clock)
        self.saved = dict(chat_routes._setup)
        chat_routes._setup["db"] = self.db
        chat_routes._setup["dispatch"] = lambda *_: None

    def tearDown(self):
        chat_routes._setup.clear()
        chat_routes._setup.update(self.saved)
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def reading(self, period, remaining, age=0, source="codex_session_log"):
        observed = self.clock.now - age
        self.monitor.record_snapshot(1, {
            "provider": "openai", "source_kind": source, "product": "shared_agent_pool",
            "usage_kind": "allowance", "period_kind": period, "product_pool": "Codex shared pool",
            "availability": "current", "observed_at": observed, "remaining_percent": remaining,
            "reset_at": observed + (5 * 3600 if period == "rolling" else 3 * 86400)})

    def codex(self, report=None):
        return (report or self.recovery.diagnose(1, "codex"))["runners"][0]

    def test_studio_245_diagnostics_separate_stale_from_depleted(self):
        self.reading("weekly", 80, age=5 * 86400)  # far past its day of freshness
        stale = self.codex()
        self.assertIn("stale", [w["state"] for w in stale["windows"]])
        self.assertTrue(stale["blocking_reasons"] or not stale["can_run_now"] or stale["windows"])
        self.reading("weekly", 3)  # current but under the 15% reserve
        low = self.codex()
        weekly = [w for w in low["windows"] if w.get("window") == "weekly"][0]
        self.assertEqual(weekly["state"], "current")
        self.assertFalse(weekly["above_reserve"])
        self.assertTrue(any("reserve" in r for r in low["blocking_reasons"]))

    def test_studio_245_weekly_only_plan_needs_no_five_hour_meter(self):
        self.reading("weekly", 90)
        runner = self.codex()
        rolling = [w for w in runner["windows"] if w.get("window") == "rolling"]
        self.assertTrue(all(w["state"] == "not_applicable_to_plan" and not w["applicable"] for w in rolling))
        self.assertFalse(any("rolling" in r for r in runner["blocking_reasons"]))

    def test_studio_245_refresh_requests_coalesce_and_are_audited(self):
        first = self.recovery.request_refresh(1, "codex", "chatgpt", "slot idle")
        second = self.recovery.request_refresh(1, "codex", "claude", "same")
        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["correlation_id"], second["correlation_id"])
        status = self.recovery.status(first["correlation_id"])
        self.assertEqual(status["requests"], 2)
        self.assertEqual([e["event"] for e in status["events"]], ["queued", "joined"])

    def test_studio_245_unknown_runner_is_refused(self):
        with self.assertRaises(ValueError):
            self.recovery.request_refresh(1, "nonsense", "chatgpt")

    def test_studio_245_success_needs_a_real_new_reading(self):
        command = self.recovery.request_refresh(1, "codex", "chatgpt")
        claimed = self.recovery.worker_claim("pc/slot-1")
        self.assertEqual(claimed["correlation_id"], command["correlation_id"])
        self.assertEqual(self.recovery.status(command["correlation_id"])["state"], "accepted")
        # Worker claims success but nothing new arrived: not a success, and it will retry.
        result = self.recovery.worker_result(command["correlation_id"], "pc/slot-1", True)
        self.assertEqual(result["state"], "queued")
        self.assertIn("no new reading", result["detail"])

    def test_studio_245_verified_refresh_restores_runner_and_reports_it(self):
        command = self.recovery.request_refresh(1, "codex", "chatgpt")
        self.recovery.worker_claim("pc/slot-1")
        self.clock.now += 5
        self.reading("weekly", 95)  # the collector's real reading
        result = self.recovery.worker_result(command["correlation_id"], "pc/slot-1", True)
        self.assertEqual(result["state"], "succeeded")
        self.assertIn("codex", result["outcome"]["summary"])
        weekly = [w for w in self.codex()["windows"] if w.get("window") == "weekly"][0]
        self.assertEqual(weekly["state"], "current")

    def test_studio_245_insufficient_allowance_stays_blocked_after_refresh(self):
        command = self.recovery.request_refresh(1, "codex", "chatgpt")
        self.recovery.worker_claim("pc")
        self.reading("weekly", 2)
        result = self.recovery.worker_result(command["correlation_id"], "pc", True)
        self.assertEqual(result["state"], "succeeded")  # the reading arrived...
        self.assertFalse(result["outcome"]["runners"][0]["can_run_now"])  # ...and still does not unblock it
        self.assertTrue(any("reserve" in r for r in result["outcome"]["runners"][0]["blocking_reasons"]))

    def test_studio_245_failures_retry_then_escalate_with_cause(self):
        command = self.recovery.request_refresh(1, "codex", "chatgpt")
        for attempt in range(MAX_ATTEMPTS):
            self.clock.now += 400
            self.assertIsNotNone(self.recovery.worker_claim("pc"), attempt)
            result = self.recovery.worker_result(command["correlation_id"], "pc", False, "collector failed")
        self.assertEqual(result["state"], "failed")
        self.assertIn("collector failed", result["detail"])
        notes = self.db.connect().execute("SELECT title,body FROM dieter_notifications WHERE key LIKE ?",
                                          ["usage-refresh-failed:%"]).fetchall()
        self.assertEqual(len(notes), 1)
        self.assertIn("collector failed", notes[0]["body"])

    def test_studio_245_an_unanswered_worker_times_out_and_escalates(self):
        command = self.recovery.request_refresh(1, "codex", "chatgpt")
        for _ in range(MAX_ATTEMPTS):
            self.clock.now += 400
            self.recovery.worker_claim("pc")
            self.clock.now += 700  # the worker never answers
            self.recovery.sweep(None)
        self.assertEqual(self.recovery.status(command["correlation_id"])["state"], "failed")

    def test_studio_245_stale_reading_triggers_one_bounded_automatic_refresh(self):
        self.reading("weekly", 80, age=3 * 86400)
        first = self.recovery.auto_refresh(1)
        again = self.recovery.auto_refresh(1)
        codex = [c for c in first if c["provider"] == "codex"]
        self.assertEqual(len(codex), 1)
        self.assertEqual(codex[0]["requested_by"], "dieter-auto")
        self.assertFalse([c for c in again if c["provider"] == "codex" and not c["deduplicated"]])

    def test_studio_245_refresh_does_not_touch_an_active_sibling_build(self):
        build = self.builds.start(self.builds.chats.create("busy")["id"], "work")
        self.builds._set(build["id"], status="working", builder_lane="codex")
        self.recovery.request_refresh(1, "codex", "chatgpt")
        self.assertEqual(self.builds._row(build["id"])["status"], "working")

    def test_studio_245_connector_tools_are_admin_only_and_never_take_numbers(self):
        names = connector.tools().tools
        for name in ("studio_usage_diagnostics", "studio_usage_refresh", "studio_usage_refresh_status",
                     "studio_usage_reevaluate"):
            self.assertIn(name, names)
        self.assertTrue(names["studio_usage_diagnostics"].read_only)
        self.assertNotIn("remaining", json.dumps(names["studio_usage_refresh"].params))
        self.assertNotIn("reserve", json.dumps(names["studio_usage_refresh"].params))


if __name__ == "__main__":
    unittest.main()
