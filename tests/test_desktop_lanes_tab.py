import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.chat import lanes as chat_lanes
from core.chat import routes as chat_routes
from database import Database


class DesktopLanesTabTests(unittest.TestCase):
    def test_update_lab_uses_checkout_from_installed_shortcut(self):
        installer = Path("scripts/install_deeter_launcher.ps1").read_text(encoding="utf-8")
        self.assertIn("sync_bertha_lab.ps1", installer)
        self.assertIn("-LabSyncPath", installer)
        path = Path("scripts/deeter_workers_app.ps1")
        # Windows PowerShell 5.1 reads unmarked files using the system code page.
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf") or path.read_bytes().isascii())
        app = path.read_text(encoding="utf-8")
        self.assertIn('New-ActionButton $workersPanel "Update Lab"', app)
        click = app.split("$updateLabBtn.Add_Click", 1)[1].split("$labTimer.Add_Tick", 1)[0]
        self.assertIn('-File "{0}"', click)
        self.assertIn("$LabSyncPath", click)
        self.assertNotIn("-Force", click)
        self.assertNotIn("-NoPull", click)
        self.assertIn("$labProcess.ExitCode", app)
        self.assertIn("$labTimer.Enabled -or (Get-Date) -lt $labResultUntil", app)
        self.assertIn("Lab is busy", app)

    def test_desktop_lanes_snapshot_formats_lanes_machines_queue_and_lab(self):
        now = 1798597320.0
        pipeline = {
            "active_builds": [
                {
                    "build_id": 1446,
                    "status": "working",
                    "report_id": 439,
                    "title": "Studio #439: Academy grading",
                    "model": "codex",
                    "builder_lane": "codex",
                    "claimed_by_worker": "curtis_laptop/slot-2",
                    "created_at": now - 600,
                },
                {
                    "build_id": 1447,
                    "status": "queued",
                    "report_id": 443,
                    "title": "Studio #443: Bertha monitor",
                    "model": "codex",
                    "builder_lane": "",
                    "claimed_by_worker": "",
                    "created_at": now - 120,
                },
            ],
            "pauses": {
                "claude": {"paused_until": None},
                "codex": {"paused_until": None},
                "antigravity": {"paused_until": now + 3600},
            },
            "machines": [
                {
                    "machine": "bertha",
                    "capacity": 2,
                    "slots": [
                        {"worker_id": "bertha/slot-1", "slot": 1, "build_id": None, "idle_reason": "file claim conflict"},
                        {"worker_id": "bertha/slot-2", "slot": 2, "build_id": None, "idle_reason": "file claim conflict"},
                    ],
                },
                {
                    "machine": "curtis_laptop",
                    "capacity": 2,
                    "slots": [
                        {"worker_id": "curtis_laptop/slot-1", "slot": 1, "build_id": None, "idle_reason": ""},
                        {"worker_id": "curtis_laptop/slot-2", "slot": 2, "build_id": 1446, "idle_reason": ""},
                    ],
                },
            ],
        }
        lab = {
            "paired": True,
            "companion_version": 2,
            "busy": True,
            "queued_campaigns": [{"id": "c1"}],
            "runs": [
                {"recipe": "calcium_loss_sweep", "state": "running", "stage": "epoch 2/5", "progress": 42},
                {"recipe": "calcium_context_sweep", "state": "completed", "stage": "", "progress": 100},
            ],
        }

        snap = chat_lanes.desktop_lanes_snapshot(pipeline, lab=lab, now=now)
        self.assertTrue(snap["ok"])
        by_key = {row["key"]: row for row in snap["lanes"]}
        self.assertEqual("running", by_key["codex"]["status"])
        self.assertEqual(4, by_key["codex"]["slots_total"])
        self.assertEqual(1, by_key["codex"]["slots_busy"])
        self.assertEqual(10, by_key["codex"]["active"][0]["elapsed_min"])
        self.assertEqual("paused", by_key["antigravity"]["status"])
        self.assertTrue(by_key["antigravity"]["paused"])
        self.assertEqual("idle", by_key["claude"]["status"])
        self.assertEqual(1, len(snap["queued"]))
        self.assertEqual(443, snap["queued"][0]["report_id"])
        self.assertEqual(2, len(snap["machines"]))
        self.assertTrue(snap["lab"]["busy"])
        self.assertEqual("calcium_loss_sweep", snap["lab"]["active_recipe"])
        self.assertEqual(42, snap["lab"]["progress"])
        self.assertEqual(1, snap["lab"]["queue_count"])

    def test_runners_status_endpoint_requires_build_token_and_returns_snapshot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(db_path=str(Path(tmp.name) / "test.db"))
        self.addCleanup(db.connect().close)
        db.init()
        db.create_user("curtis@example.com", "Curtis", "pw", role="admin")

        prev_setup = dict(chat_routes._setup)
        self.addCleanup(lambda: chat_routes._setup.update(prev_setup))
        chat_routes._setup.update(db=db, builds=None, store=None)

        app = FastAPI()
        app.include_router(chat_routes.router)
        client = TestClient(app)

        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "test-build-token-123"}):
            denied = client.get("/chat/api/runners/status")
            self.assertEqual(401, denied.status_code)

            wrong = client.get("/chat/api/runners/status", headers={"X-Dieter-Build": "wrong"})
            self.assertEqual(401, wrong.status_code)

            ok = client.get("/chat/api/runners/status", headers={"X-Dieter-Build": "test-build-token-123"})
            self.assertEqual(200, ok.status_code)
            body = ok.json()
            self.assertTrue(body["ok"])
            self.assertEqual(["codex", "claude", "antigravity", "deepseek", "claude_duet"], [r["key"] for r in body["lanes"]])
            self.assertIn("lab", body)
            self.assertIn("machines", body)
            self.assertIn("queued", body)

    def test_desktop_app_ps1_has_running_lanes_tab_and_balanced_braces(self):
        script = Path("scripts/deeter_workers_app.ps1").read_text(encoding="utf-8")
        self.assertIn("Running Lanes", script)
        self.assertIn("Local Workers", script)
        self.assertIn("/chat/api/runners/status", script)
        self.assertIn("DeeterBufferedPanel", script)
        self.assertIn("New-RoundedRectPath", script)
        self.assertIn("Add_Paint", script)
        self.assertIn("X-Dieter-Build", script)
        # Ensure braces and parentheses are balanced across the PowerShell script
        self.assertEqual(script.count("{"), script.count("}"))
        self.assertEqual(script.count("("), script.count(")"))


if __name__ == "__main__":
    unittest.main()
