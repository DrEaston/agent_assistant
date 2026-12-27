"""Checks for the Windows Deeter Workers launcher app and installer scripts."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class WindowsWorkerLauncherTests(unittest.TestCase):
    def test_launcher_app_manages_codex_and_ask_scheduled_tasks(self):
        app = (ROOT / "scripts" / "deeter_workers_app.ps1").read_text(encoding="utf-8")
        for expected in (
            "Dieter Codex worker",
            "Dieter Ask companion",
            "Dieter Antigravity worker",
            "Schedule.Service",
            "Start-ScheduledTask",
            "Stop-ScheduledTask",
            "Stop-WorkerProcesses",
            "ask_deeter_companion.py",
            "codex_build_worker.py",
            "Get-ScheduledTask",
            "Start All",
            "Restart All",
            "Stop All",
            "[switch]$AutoStart",
            "https://askdieter.ai",
        ):
            self.assertIn(expected, app)
        self.assertNotIn("Start-Sleep", app)
        self.assertEqual(app.count("{"), app.count("}"))

    def test_launcher_installer_creates_icon_and_shortcuts(self):
        installer = (ROOT / "scripts" / "install_deeter_launcher.ps1").read_text(encoding="utf-8")
        for expected in (
            "deeter_workers_app.ps1",
            "deeter_workers.ico",
            "Deeter Workers.lnk",
            "WScript.Shell",
            "CreateShortcut",
            "-WindowStyle Hidden -STA",
            "-AutoStart",
        ):
            self.assertIn(expected, installer)
        self.assertEqual(installer.count("{"), installer.count("}"))


if __name__ == "__main__":
    unittest.main()
