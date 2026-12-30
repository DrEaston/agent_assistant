"""Exercise the real sync script without access to a scheduled task or a live companion."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/sync_bertha_lab.ps1"
SHELL = shutil.which("powershell") or shutil.which("pwsh")
PACKAGES = ("scripts/ask_deeter_bakeoff", "scripts/calcium_bakeoff")
PROTECTED = ("p24.py", "bertha_gpu.py", "bertha_lab.py", "lab_runner.py", "manifest.json", "device.token")


class SyncContract(unittest.TestCase):
    def test_windows_defaults_and_safety_guards(self):
        code = SCRIPT.read_text(encoding="ascii")
        for fragment in ("#requires -Version 5.1", "SupportsShouldProcess", "$PSScriptRoot",
                         r"$env:USERPROFILE 'Deeter\companion'", "Deeter Ask - Bertha P24",
                         "pull --ff-only origin main", "lab_runner.py", "ReparsePoint", "current.json"):
            self.assertIn(fragment, code)
        self.assertLess(code.index("$PSCmdlet.ShouldProcess"), code.index("pull --ff-only"))
        self.assertLess(code.index("Backup-LabFolder $lab"), code.index("Stop-ScheduledTask"))


# No real process queries, scheduled tasks, or network calls. Keep the actual
# filesystem operations and run the script in its own PowerShell scope.
HARNESS = r"""
$ErrorActionPreference = 'Stop'
$global:state = 'Running'
function Get-ScheduledTask($TaskName, $TaskPath) {
    if ($TaskName -ne 'Fixture') { throw 'unexpected task' }
    [pscustomobject]@{ TaskName = $TaskName; TaskPath = '\'; State = $global:state }
}
function Stop-ScheduledTask($InputObject) {
    Write-Output 'TASK STOP'
    $global:state = 'Ready'
    if ($env:FAIL_COPY) {
        Rename-Item -LiteralPath (Join-Path $env:FIXTURE_REPO 'core/chat/lab_scoring.py') -NewName 'missing'
    }
}
function Start-ScheduledTask($InputObject) {
    Write-Output 'TASK START'
    $global:state = 'Running'
}
function Get-CimInstance($ClassName, $Filter) {
    if ($env:JOB) { [pscustomobject]@{ CommandLine = $env:JOB } }
}
"""

FAKE_GIT = r"""
function git {
    $global:LASTEXITCODE = 0
    switch ($args[2]) {
        'branch' { 'main' }
        'rev-parse' { 'fixture' }
        'ls-files' { }
        'pull' { Write-Output 'PULL'; if ($env:FAIL_PULL) { $global:LASTEXITCODE = 1 } }
        'diff' { }
        'ls-tree' { 'run_bakeoff.py', 'models.py', 'README.md', 'token.py', 'credentials.py',
                    'p24.py', 'bertha_gpu.py', 'bertha_lab.py', 'lab_runner.py', 'manifest.json' }
        default { throw 'Unexpected git command' }
    }
}
"""


@unittest.skipUnless(SHELL, "PowerShell required")
class SyncScript(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "test companion"
        self.lab = self.root / "lab-v2"
        self.repo = Path(temp.name) / "source"
        self.journal = self.root / "Dieter/lab-state/current.json"
        self.journal.parent.mkdir(parents=True)
        self.modules = ["core/chat/lab_recipes.py", "core/chat/lab_scoring.py"]
        for package in PACKAGES:
            self.modules.extend(f"{package}/{name}" for name in ("run_bakeoff.py", "models.py"))
        for relative in self.modules:
            for folder, content in ((self.repo, "upstream"), (self.lab, "old")):
                path = folder / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
        for name in PROTECTED:
            (self.lab / name).write_text("local")
        for name in (*PROTECTED, "token.py", "credentials.py", "README.md", "untracked.py"):
            (self.repo / PACKAGES[0] / name).write_text("excluded")

    def sync(self, flags="", success=True, real_git=False, **env):
        harness = HARNESS if real_git else HARNESS + FAKE_GIT
        command = "& $env:SYNC_SCRIPT -RepoPath $env:FIXTURE_REPO -CompanionRoot $env:FIXTURE_ROOT -TaskName Fixture"
        result = subprocess.run(
            [SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", harness + command + " " + flags],
            env=dict(os.environ, LOCALAPPDATA=str(self.root), SYNC_SCRIPT=str(SCRIPT),
                     FIXTURE_ROOT=str(self.root), FIXTURE_REPO=str(ROOT if real_git else self.repo),
                     JOB=env.get("JOB", ""), FAIL_COPY=env.get("FAIL_COPY", ""), FAIL_PULL=env.get("FAIL_PULL", "")),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout

    def assert_untouched(self, output):
        self.assertNotIn("TASK", output)
        self.assertFalse(list(self.root.glob("backup-before-sync-*")))
        for relative in self.modules:
            self.assertEqual((self.lab / relative).read_text(), "old")

    def test_backup_allowlist_and_restart(self):
        self.journal.write_text(json.dumps({"event": {"state": "completed"}}))
        output = self.sync()
        self.assertIn("PULL", output)
        self.assertLess(output.index("TASK STOP"), output.index("TASK START"))
        backup, = self.root.glob("backup-before-sync-*")
        self.assertRegex(backup.name, r"^backup-before-sync-\d{8}-\d{6}$")
        for relative in self.modules:
            self.assertEqual((backup / relative).read_text(), "old")
            self.assertEqual((self.lab / relative).read_text(), "upstream")
        for name in PROTECTED:
            self.assertEqual((self.lab / name).read_text(), "local")
        self.assertFalse((backup / "device.token").exists())
        self.assertEqual({p.name for p in (self.lab / PACKAGES[0]).iterdir()}, {"models.py", "run_bakeoff.py"})

    def test_dry_run(self):
        output = self.sync("-WhatIf")
        self.assertNotIn("PULL", output)
        self.assert_untouched(output)

    def test_unfinished_run_and_explicit_override(self):
        self.journal.write_text(json.dumps({"id": "fixture", "checkpoint": "dieter-lab-fixture"}))
        self.assert_untouched(self.sync(success=False))
        output = self.sync("-NoPull -Force")
        self.assertNotIn("PULL", output)
        self.assertIn("TASK START", output)

    def test_standalone_process_blocks_restart(self):
        self.assert_untouched(self.sync(success=False, JOB="python -m scripts.calcium_bakeoff.run_bakeoff"))

    def test_failed_pull_or_missing_source_stops_before_backup(self):
        self.assert_untouched(self.sync(success=False, FAIL_PULL="yes"))
        (self.repo / self.modules[-1]).unlink()
        self.assert_untouched(self.sync("-NoPull", success=False))

    def test_copy_failure_restores_installed_modules_and_task(self):
        output = self.sync(success=False, FAIL_COPY="yes")
        self.assertIn("TASK START", output)
        for relative in self.modules:
            self.assertEqual((self.lab / relative).read_text(), "old")

    @unittest.skipUnless((ROOT / ".git").exists(), "requires a checkout")
    def test_local_commit_with_real_git(self):
        self.sync("-NoPull", real_git=True)
        for package in PACKAGES:
            for module in (ROOT / package).glob("*.py"):
                self.assertEqual((self.lab / package / module.name).read_bytes(), module.read_bytes())
