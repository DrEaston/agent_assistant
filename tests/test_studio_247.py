"""Codex runner controls with a verified readback (Studio #247). Made-up data only."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant import connector
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.connector.tools import ToolError, connector_app
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id


class Studio247Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "c.db")); self.db.init()
        self.user = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda _: None)
        self.app = connector_app.set("ChatGPT")
        patch = mock.patch("core.chat.routes.builds", return_value=self.builds)
        patch.start(); self.addCleanup(patch.stop)

    def tearDown(self):
        connector_app.reset(self.app); reset_current_user_id(self.user)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()

    def allowance(self, remaining, days_left=3.0, age=0):
        now = time.time()
        UsageMonitor(self.db).record_snapshot(1, {
            "provider": "openai", "source_kind": "codex_session_log", "product": "shared_agent_pool",
            "usage_kind": "allowance", "period_kind": "weekly", "product_pool": "Codex shared pool",
            "availability": "current", "observed_at": now - age, "remaining_percent": remaining,
            "reset_at": now + days_left * 86400})

    def slots(self, n=2):
        for i in range(1, n + 1):
            self.builds.codex_checkin({"worker_id": f"pc/slot-{i}", "dieter_repo": True, "slots": n})

    def codes(self, state):
        return [g["code"] for g in state["gates"]]

    def test_studio_247_strict_pace_gate_names_threshold_and_next_time(self):
        self.builds.set_codex_slots(1, 2); self.slots(); self.allowance(40, days_left=4)
        state = connector.codex_controls({})
        self.assertIn("strict_pace", self.codes(state))
        self.assertFalse(state["second_slot_open"])
        self.assertGreater(state["allowance"]["effective_threshold_percent"], 50)
        self.assertGreater(state["gates"][0]["next_eligible_at"], time.time())
        self.assertEqual(1, state["machines"][0]["effective_slots"])
        self.assertTrue(state["scheduler_honors_setting"])

    def test_studio_247_open_when_reading_has_room_and_matches_scheduler(self):
        self.builds.set_codex_slots(1, 2); self.slots(); self.allowance(90, days_left=3)
        state = connector.codex_controls({})
        self.assertEqual([], state["gates"])
        self.assertEqual(2, state["machines"][0]["effective_slots"])
        self.assertTrue(state["second_slot_open"])

    def test_studio_247_stale_and_unknown_readings_are_distinct(self):
        self.builds.set_codex_slots(1, 2); self.slots()
        self.assertIn("unknown_reading", self.codes(connector.codex_controls({})))
        self.allowance(90, age=3 * 3600)
        self.assertIn("stale_reading", self.codes(connector.codex_controls({})))

    def test_studio_247_personal_reserve_and_provider_hold(self):
        self.builds.set_codex_slots(1, 2); self.slots(); self.allowance(10, days_left=6)
        self.builds.set_codex_allowance_policy(1, "reserve", 15)
        self.assertIn("personal_reserve", self.codes(connector.codex_controls({})))
        self.builds.pause_codex(1, time.time() + 600)
        state = connector.codex_controls({})
        self.assertIn("local_hold_or_provider_limit", self.codes(state))
        self.assertEqual(1, state["machines"][0]["effective_slots"])

    def test_studio_247_slot_mismatch_is_reported(self):
        self.builds.set_codex_slots(1, 2); self.slots(1); self.allowance(90)
        state = connector.codex_controls({})
        self.assertEqual(1, state["machines"][0]["effective_slots"])
        self.assertEqual(1, state["machines"][0]["live_slots"])
        with mock.patch.object(self.builds, "_live_machines", return_value={}):
            self.assertIn("no_worker_checked_in", self.codes(connector.codex_controls({})))

    def test_studio_247_write_needs_authorization_and_approvals(self):
        base = {"action": "set", "reason": "r", "request_id": "a", "slots": 2}
        with self.assertRaisesRegex(ToolError, "explicitly asks"):
            connector.codex_controls(base)
        state = connector.codex_controls(dict(base, authorized=True))
        self.assertEqual(2, state["configured"]["slots"]); self.assertTrue(state["persisted_matches"])
        for extra, text in (({"mode": "reserve"}, "approve_policy"), ({"reserve": 5}, "approve_reserve"),
                            ({"mode": "always_on"}, "always_on")):
            with self.assertRaisesRegex(ToolError, text):
                connector.codex_controls(dict(base, authorized=True, request_id="b" + text, **extra))
        self.assertEqual(15, self.builds.codex_minimum_reserve(1))
        self.assertEqual("strict_pace", self.builds.codex_slot_mode(1))

    def test_studio_247_approved_mode_and_reserve_change_is_audited(self):
        state = connector.codex_controls({"action": "set", "reason": "r", "request_id": "m", "mode": "reserve",
                                          "reserve": 20, "approve_policy": True, "approve_reserve": True,
                                          "authorized": True})
        self.assertEqual("reserve", state["configured"]["mode"]); self.assertEqual(20, state["configured"]["reserve_percent"])
        row = self.db.connect().execute("SELECT actor, changes_json FROM dieter_runner_control_events").fetchone()
        self.assertEqual("ChatGPT", row["actor"]); self.assertIn("reserve", row["changes_json"])

    def test_studio_247_retry_is_idempotent_and_stale_expectation_conflicts(self):
        args = {"action": "set", "reason": "r", "request_id": "same", "slots": 2, "authorized": True}
        connector.codex_controls(args)
        self.builds.set_codex_slots(1, 1)  # someone else changes it
        again = connector.codex_controls(args)
        self.assertTrue(again["already_applied"]); self.assertEqual(1, again["configured"]["slots"])
        with self.assertRaisesRegex(ToolError, "since you read"):
            connector.codex_controls(dict(args, request_id="new", expected_slots=2))

    def test_studio_247_concurrent_same_request_writes_once(self):
        args = {"action": "set", "reason": "r", "request_id": "race", "slots": 2, "authorized": True}
        results = []; self.builds._conn()
        threads = [threading.Thread(target=lambda: results.append(self.builds.change_codex_controls(1, 'ChatGPT', 'r', 'connector', 'race', slots=2))) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        n = self.db.connect().execute("SELECT COUNT(*) FROM dieter_runner_control_events").fetchone()[0]
        self.assertEqual(1, n)

    def test_studio_247_ui_and_connector_share_the_same_setting(self):
        self.builds.set_codex_slots(1, 2)
        self.assertEqual(2, connector.codex_controls({})["configured"]["slots"])
        connector.codex_controls({"action": "set", "reason": "r", "request_id": "x", "slots": 1, "authorized": True})
        self.assertEqual(1, self.builds.codex_slots_summary(1)["setting"])

    def test_studio_247_running_builds_untouched_by_lowering_slots(self):
        self.builds.set_codex_slots(1, 2)
        state = connector.codex_controls({"action": "set", "reason": "r", "request_id": "low", "slots": 1,
                                          "authorized": True})
        self.assertFalse(state["pause"]["active_builds_affected"])


if __name__ == "__main__":
    unittest.main()
