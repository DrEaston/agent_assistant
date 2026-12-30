"""Studio #443. A phone view of two independent check-ins, using synthetic devices."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from apps.issues import routes as studio
from core.chat import bertha_monitor, research, routes
from core.chat.builds import Builds
from core.chat.lab_store import LabStore, Refused
from core.chat.store import ChatStore
from core.conversation.companion import CompanionBroker
from database import Database, reset_current_user_id, set_current_user_id


class BerthaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name) / "monitor.db"))
        self.db.init()
        self.addCleanup(reset_current_user_id, set_current_user_id(1))
        self.report = self.db.add_app_feedback_report("Example task", "Studio", "", "", "", "", "example")
        self.chats = ChatStore(self.db)
        self.builds = Builds(self.db, self.chats, dispatch=lambda *_: None)
        self.lab = LabStore(self.db)
        self.now = time.time()
        self.broker = CompanionBroker(clock=lambda: self.now, evidence_ttl=60)
        self.pin = "paired-device"
        self.enterContext(patch.dict(os.environ, DIETER_MACHINE_LANES='{"primary":"pc-a"}'))
        self.enterContext(patch.multiple(routes, _ask_companion=self.broker,
                                        _ask_companion_lanes=lambda lane, user: self.pin,
                                        _lab_versions={(1, self.pin): 4},
                                        builds=lambda: self.builds, lab_store=lambda: self.lab))
        self.enterContext(patch.dict(studio._state, require_admin=lambda request: None))
        app = FastAPI()
        app.include_router(studio.router)
        app.include_router(routes.router)
        self.client = TestClient(app, follow_redirects=False)

    def worker(self, age=0, host="pc-a"):
        self.builds._conn().execute(
            "INSERT OR REPLACE INTO dieter_codex_workers (worker_id, seen_at, capabilities_json, machine_id, slot, slots) "
            "VALUES (?, ?, '{}', ?, 1, 2)", (host + "/slot-1", self.now - age, host))
        self.db._commit()

    def heartbeat(self):
        self.broker.heartbeat(1, self.pin, ["demo-model"], "private-evidence")

    def snapshot(self):
        return bertha_monitor.snapshot(self.builds, 1, now=self.now)

    def test_both_clocks_and_pairing(self):
        self.assertEqual("offline", self.snapshot()["health"])
        self.worker(240)
        self.heartbeat()
        self.now += 60
        self.assertEqual("healthy", self.snapshot()["health"])
        self.now += 1
        self.broker.heartbeat(1, "unrelated", ["other"], "other")
        self.worker(host="pc-b")
        self.assertEqual("offline", self.snapshot()["health"])
        last = self.broker.last_seen(1, worker_id=self.pin)
        self.assertFalse(last["fresh"])
        self.assertEqual("private-evidence", last["evidence"])
        self.assertIsNone(self.broker.capability(1, worker_id=self.pin))
        self.worker()
        data = self.snapshot()
        self.assertEqual("degraded", data["health"])
        self.assertIn("Dieter Ask companion", data["message"])
        self.assertIn("1m 1s ago", data["companion"]["seen"])
        self.heartbeat()
        self.worker(301)
        data = self.snapshot()
        self.assertEqual("degraded", data["health"])
        self.assertIn("Dieter Codex worker", data["message"])
        self.worker()
        with patch.dict(os.environ, DIETER_MACHINE_LANES=""):
            self.assertEqual("offline", self.snapshot()["health"])
            self.assertIn("No primary computer", self.client.get(studio.BERTHA).text)
        self.pin = None
        self.assertEqual("offline", self.snapshot()["health"])

    def build(self, host, status="working", owner=1):
        chat_id = self.chats.create("Example")["id"]
        cur = self.builds._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id,user_id,request,status,model,report_id,claimed_by_worker,"
            "created_at,updated_at,pull_request,stop_source) VALUES (?,?,'example',?,'codex',?,?,?,?,42,?)",
            (chat_id, owner, status, self.report, host + "/slot-1", self.now, self.now,
             "Worker timeout (private-device)" if status == "failed" else ""))
        self.db._commit()
        return cur.lastrowid

    def test_admin_page_and_scoped_history(self):
        self.worker()
        self.heartbeat()
        self.build("pc-a", "failed")
        active = self.build("pc-a")
        other = self.build("pc-b")
        foreign = self.build("pc-a", owner=2)
        run = self.lab.request_run(1, "ask_cpu_floor")
        self.lab.report(1, {"run": run, "state": "running", "stage": "bake-off", "progress": 17})
        monitor = research.ResearchMonitor()
        lease = monitor.exchange(1, self.pin, self.pin, {})["research_probe"]
        monitor.exchange(1, self.pin, self.pin, dict(lease=lease, cpu=50, ram=512, gpu="clear", vram=1024))
        with patch.object(research, "monitor", monitor), patch.object(routes, "lab_notebooks") as notebooks:
            response = self.client.get(studio.BERTHA)
            notebooks.assert_not_called()
        self.assertEqual(200, response.status_code)
        for phrase in ("Healthy", "Slot 1", "Slot 2", "512 MiB RAM", "1024 MiB VRAM", "Sampled", "Companion v4",
                       "demo-model", "Example task", f"Stop build #{active}", "Worker timeout", "PR #42",
                       "Recent Lab runs", "bake-off", "17%", "Pause Codex", "Stop run", 'value="bertha"'):
            self.assertIn(phrase, response.text)
        for phrase in ("private-device", "private-evidence", self.pin, f"Build #{other}", f"Build #{foreign}"):
            self.assertNotIn(phrase, response.text)

    def test_admin_required(self):
        def deny(request):
            raise HTTPException(403)
        with patch.dict(studio._state, require_admin=deny):
            self.assertEqual(403, self.client.get(studio.BERTHA).status_code)

    def test_active_campaign_and_queue_controls(self):
        campaign = self.lab.start_campaign(1, "kiwi_autonomous_ladder")["campaign_id"]
        self.lab.start_campaign(1, "calcium_autonomous_ladder")
        for action in ("pause", "resume", "stop"):
            path = "/lab/campaign/" + action
            html = self.client.get(studio.BERTHA).text
            self.assertIn("Queued", html)
            self.assertIn(f'action="{path}"', html)
            result = self.client.post(path, data={"campaign": campaign, "then": "bertha"})
            self.assertTrue(result.headers["location"].startswith(studio.BERTHA + "?said="))

    def test_chat_only_build_stop_preserves_api_default(self):
        with (patch.dict(routes._setup, allowed=lambda request: True),
              patch.object(self.builds, "stop", return_value=({"id": 2}, "Stopped"))):
            path = "/chat/api/builds/2/stop"
            result = self.client.post(path + "?then=bertha")
            self.assertEqual(studio.BERTHA + "?said=Stopped", result.headers["location"])
            self.assertTrue(self.client.post(path + "?then=//example.org").json()["ok"])

    def test_control_returns_are_allowlisted(self):
        with (patch.object(studio, "require_report", return_value={}),
              patch.object(studio, "claude_state", return_value={"build": {"id": 2, "status": "working"}}),
              patch.object(self.builds, "stop") as stop, patch.object(routes, "lab_control"),
              patch.object(self.lab, "request_stop")):
            for path, data, default in (
                (studio.NOW + "/lane-pause", {"runner": "codex"}, studio.NOW),
                (studio.NOW + "/codex-slots", {"slots": 2}, studio.NOW),
                ("/apps/issues/1/stop-build", {"build_id": 2}, "/apps/issues/1"),
                ("/lab/campaign/pause", {"campaign": "sample"}, "/lab"),
                ("/lab/stop", {"run": "sample"}, "/lab"),
            ):
                for then, expected in (("bertha", studio.BERTHA), ("https://example.org", default), ("", default)):
                    with self.subTest(path=path, then=then):
                        response = self.client.post(path, data=dict(data, then=then))
                        self.assertEqual(303, response.status_code)
                        url = urlsplit(response.headers["location"])
                        self.assertEqual(("", expected), (url.netloc, url.path))
                        if default == "/lab":
                            self.assertIn("said=", url.query)
            stop.reset_mock()
            result = self.client.post("/apps/issues/1/stop-build", data={"then": "bertha", "build_id": 1})
            stop.assert_not_called()
            self.assertTrue(result.headers["location"].startswith(studio.BERTHA + "?problem="))
        with patch.object(routes, "lab_control", side_effect=Refused("Unavailable")):
            result = self.client.post("/lab/campaign/resume", data={"then": "bertha"})
            self.assertEqual(studio.BERTHA + "?problem=Unavailable", result.headers["location"])
