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
        with mock.patch.object(self.builds, "claude_capacity",
                               return_value={"allowed": False, "reason": "personal reserve"}):
            result = connector.runner_pause({"runner": "claude", "action": "clear", "pause_kind": "local",
                                             "reason": "fresh quota contradicts stale hold", "source": "usage readback",
                                             "authorized": True})
        self.assertIsNone(result["local_hold_until"])
        self.assertAlmostEqual(manual, result["paused_until"], delta=1)
        self.assertEqual("personal reserve", result["other_gates"][0]["reason"])

    def test_studio_243_mutation_requires_explicit_authorization(self):
        with self.assertRaisesRegex(ToolError, "explicitly asks"):
            connector.runner_pause({"runner": "codex", "action": "clear", "pause_kind": "local",
                                    "reason": "stale", "source": "chat"})

