"""Runner pause inspection and recovery controls (Studio #243)."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.assistant import connector
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.connector.tools import ToolError, connector_app
from database import Database, reset_current_user_id, set_current_user_id


class Studio243RunnerPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "pause.db")); self.db.init()
        self.user = set_current_user_id(1)
        self.builds = Builds(self.db, ChatStore(self.db), dispatch=lambda _: None)
        self.app = connector_app.set("ChatGPT")
        patch = mock.patch("core.chat.routes.builds", return_value=self.builds)
        patch.start(); self.addCleanup(patch.stop)

    def tearDown(self):
        connector_app.reset(self.app); reset_current_user_id(self.user)
        if self.db.conn: self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_243_manual_pause_is_separate_audited_and_does_not_touch_active_builds(self):
        expiry = time.time() + 600
        result = connector.runner_pause({"runner": "claude", "action": "set", "pause_kind": "manual",
                                         "expires_at": expiry, "reason": "requested maintenance",
                                         "source": "Studio #243", "authorized": True})
        self.assertAlmostEqual(expiry, result["manual_pause_until"], delta=1)
        self.assertIsNone(result["local_hold_until"])
        self.assertFalse(result["active_builds_affected"])
        self.assertEqual("ChatGPT", result["latest_change"]["actor"])
        self.assertEqual("manual", result["latest_change"]["pause_kind"])

    def test_studio_243_clear_stale_local_hold_rechecks_gates_and_keeps_manual_pause(self):
        self.builds.set_setting(1, "paused_until", time.time() + 300)
        manual = time.time() + 600
        self.builds.change_runner_pause(1, "claude", "set", "manual", "test", "reason", "test", manual)
        result = connector.runner_pause({"runner": "claude", "action": "clear", "pause_kind": "local",
                                         "reason": "stale local hold", "source": "admin check",
                                         "authorized": True})
        self.assertIsNone(result["local_hold_until"])
        self.assertAlmostEqual(manual, result["paused_until"], delta=1)
        self.assertEqual([], result["other_gates"])

    def test_clear_all_records_one_change_and_wakes_queue_even_if_dispatch_fails(self):
        for runner, key in (("claude", "paused_until"), ("codex", "codex_paused_until"),
                            ("antigravity", "antigravity_paused_until")):
            with self.subTest(runner=runner):
                self.builds.set_setting(1, key, time.time() + 300)
                self.builds.set_setting(1, f"{runner}_manual_paused_until", time.time() + 600)
                with mock.patch.object(self.builds, "drain", side_effect=RuntimeError) as drain:
                    status = connector.runner_pause({"runner": runner, "action": "clear", "pause_kind": "all",
                                                     "reason": "recovered", "source": "test", "authorized": True})
                drain.assert_called_once_with(1)
                for field in ("paused_until", "local_hold_until", "manual_pause_until"):
                    self.assertIsNone(status[field])
                events = self.db.connect().execute(
                    "SELECT action,pause_kind,actor,reason FROM dieter_runner_pause_events WHERE runner=?",
                    (runner,)).fetchall()
                self.assertEqual([tuple(row) for row in events], [("clear", "all", "ChatGPT", "recovered")])

    def test_clear_all_dispatches_eligible_work_without_waiting_for_a_tick(self):
        build = self.builds.start(self.builds.chats.create("queue test")["id"], "work")
        self.builds._set(build["id"], status="queued", builder_lane="")
        self.builds.set_setting(1, "paused_until", time.time() + 300)
        self.builds.set_setting(1, "claude_manual_paused_until", time.time() + 600)
        with mock.patch.object(self.builds, "dispatch") as dispatch:
            self.builds.drain(1)
            dispatch.assert_not_called()
            connector.runner_pause({"runner": "claude", "action": "clear", "pause_kind": "all",
                                    "reason": "recovered", "authorized": True})
            dispatch.assert_called_once_with(build["id"])
        self.assertEqual(self.builds._row(build["id"])["status"], "starting")

    def test_all_is_clear_only(self):
        with mock.patch.object(self.builds, "drain") as drain, self.assertRaisesRegex(ToolError, "clear"):
            connector.runner_pause({"runner": "codex", "action": "set", "pause_kind": "all",
                                    "reason": "test", "authorized": True, "expires_at": time.time() + 300})
        drain.assert_not_called()
        self.assertIsNone(self.builds.runner_pause_status(1, "codex")["latest_change"])

    def test_studio_243_mutation_requires_explicit_authorization(self):
        with self.assertRaisesRegex(ToolError, "explicitly asks"):
            connector.runner_pause({"runner": "codex", "action": "clear", "pause_kind": "local",
                                    "reason": "stale", "source": "chat"})

