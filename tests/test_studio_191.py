"""Studio #191: a switch for Codex slots per PC (1 or 2) on Now, a route and a connector tool."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from apps.issues import connector
from apps.issues import routes as studio
from core import now
from core.chat import routes as chat_routes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class CodexSlotsSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / "slots.db"))
        self.db.init()
        self.addCleanup(lambda: self.db.conn and self.db.conn.close())
        token = set_current_user_id(1)
        self.addCleanup(lambda: reset_current_user_id(token))
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        env.start()
        self.addCleanup(env.stop)
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)
        setup = mock.patch.dict(chat_routes._setup, {"db": self.db, "dispatch": lambda *_: None})
        setup.start()
        self.addCleanup(setup.stop)
        room = mock.patch.object(Builds, "codex_allowance_room", return_value=True)
        room.start()
        self.addCleanup(room.stop)

    def checkin(self, slots=2):
        conn = self.builds._conn()
        for slot in range(1, slots + 1):
            conn.execute("INSERT OR REPLACE INTO dieter_codex_workers (worker_id, seen_at, machine_id, slot, slots) "
                         "VALUES (?, ?, 'pc', ?, ?)", (f"pc/slot-{slot}", time.time(), slot, slots))
        self.db._commit()

    def running(self, worker):
        chat = self.chats.create("Slot test")
        at = time.time()
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, model, builder_lane, claimed_by_worker, "
            "created_at, updated_at) VALUES (?, 1, 'Test', 'working', 'codex', 'codex', ?, ?, ?)",
            (chat["id"], worker, at, at))
        self.db._commit()
        return cur.lastrowid

    def test_studio_191_setting_is_one_or_two_and_sets_capacity(self):
        self.checkin(2)
        self.assertEqual(self.builds.machine_capacity(1, "pc")["capacity"], 1)
        self.assertEqual(self.builds.set_codex_slots(1, 2), 2)
        self.assertEqual(self.builds.machine_capacity(1, "pc")["capacity"], 2)
        for bad in (0, 3, "two", None):
            with self.assertRaises(ValueError):
                self.builds.set_codex_slots(1, bad)
        self.assertEqual(self.builds.codex_slots_setting(1), 2)

    def test_studio_191_lowering_stops_new_claims_but_not_a_running_build(self):
        self.checkin(2)
        self.builds.set_codex_slots(1, 2)
        first, second = self.running("pc/slot-1"), self.running("pc/slot-2")
        self.builds.set_codex_slots(1, 1)
        self.assertTrue(self.builds._machine_full(1, "pc", 1))
        for build in (first, second):
            self.assertEqual(self.builds._row(build)["status"], "working")
            self.assertIsNone(self.builds.fence(build, f"pc/slot-{1 if build == first else 2}"))
        summary = self.builds.codex_slots_summary(1)
        self.assertEqual(summary["setting"], 1)
        self.assertEqual(summary["machines"][0]["limit_reason"], "the slots setting is 1")

    def test_studio_191_now_route_saves_the_switch(self):
        request = SimpleNamespace()
        with mock.patch.object(studio, "admin"), mock.patch.object(studio, "_user_id", return_value=1):
            answer = studio.studio_codex_slots(request, slots=2)
            self.assertEqual(answer.status_code, 303)
            self.assertEqual(self.builds.codex_slots_setting(1), 2)
            with self.assertRaises(HTTPException):
                studio.studio_codex_slots(request, slots=5)
        self.assertEqual(self.builds.codex_slots_setting(1), 2)

    def test_studio_191_connector_tool_sets_and_reports(self):
        self.checkin(2)
        with mock.patch.object(connector, "_admin"):
            result = connector.set_codex_slots({"slots": 2})
            self.assertEqual(result["setting"], 2)
            self.assertEqual(result["machines"][0]["capacity"], 2)
            with self.assertRaises(ToolError):
                connector.set_codex_slots({"slots": 3})
        self.assertIn("studio_set_codex_slots", connector.tools().tools)

    def test_studio_191_now_shows_the_switch_with_capacity_and_idle_reason(self):
        self.checkin(2)
        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        data = now.build_now(builds=[], for_you=[], questions=[], startables=[])
        html = studio.render("studio_now.html", request, title="Now", now=data, builds_ready=False,
                             current="/apps/issues/now", stuck=[],
                             always_on={"on": False, "paused": "", "runner_preference": "codex",
                                        "credits_reminder": False},
                             codex_slots=self.builds.codex_slots_summary(1)).body.decode()
        for text in ("Codex slots per PC: 1", "/apps/issues/now/codex-slots", "Use 2", "the slots setting is 1",
                     "idle: the slots setting is 1"):
            self.assertIn(text, html)


if __name__ == "__main__":
    unittest.main()
