"""Exercise the real sync script without access to a scheduled task or a live companion."""

import ast
import hashlib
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
PROTECTED = ("p24.py", "bertha_gpu.py", "bertha_lab.py", "lab_runner.py", "device.token")


class SyncContract(unittest.TestCase):
    def test_opt_in_user_schedule(self):
        code = SCRIPT.with_name("install_bertha_lab_autosync.ps1").read_text(encoding="ascii")
        for fragment in ("Deeter Lab - Bertha AutoSync", "sync_bertha_lab.ps1", "-OnlyIfChanged",
                         "-LogonType Interactive -RunLevel Limited", "-Minutes 15",
                         "-AllowStartIfOnBatteries", "-DontStopIfGoingOnBatteries",
                         "-MultipleInstances IgnoreNew", "Register-ScheduledTask"):
            self.assertIn(fragment, code)
        self.assertNotIn("-Force", code)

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
    if ($env:LOCK_LAUNCHER) {
        $global:lock = [IO.File]::OpenRead((Join-Path $env:FIXTURE_ROOT 'p24.py'))
    }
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
        'rev-parse' { if ($global:pulled) { 'b' * 40 } else { 'a' * 40 } }
        'merge-base' { }
        'ls-files' { }
        'pull' { $global:pulled = $true; Write-Output 'PULL'; if ($env:FAIL_PULL) { $global:LASTEXITCODE = 1 } }
        'diff' {
            if ($args -contains '--name-only' -and $args[-1] -ccontains $env:CHANGED) { $env:CHANGED }
        }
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
        self.launcher = self.root / "p24.py"
        self.manifest = self.lab / "manifest.json"
        self.repo = Path(temp.name) / "source"
        self.journal = self.root / "Dieter/lab-state/current.json"
        self.journal.parent.mkdir(parents=True)
        self.original = b"\xef\xbb\xbf# local\r\nPINNED = {'old': 'hash'}  # keep {}\r\nprint(PINNED)\r\n"
        self.launcher.write_bytes(self.original)
        self.modules = ["core/chat/lab_recipes.py", "core/chat/lab_scoring.py", "core/chat/lab_crash.py",
                        "core/chat/lab_trials.py", "scripts/lab_evidence.py", "scripts/lab_backup.py", "scripts/research_probe.py"]
        for package in PACKAGES:
            self.modules.extend(f"{package}/{name}" for name in ("run_bakeoff.py", "models.py"))
        for relative in self.modules:
            for folder, content in ((self.repo, "upstream"), (self.lab, "old")):
                path = folder / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
        for name in PROTECTED:
            (self.lab / name).write_text("local")
        self.manifest.write_bytes(b"{}")
        (self.lab / "core/chat/local.py").write_bytes(b"# local\r\n")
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
                     CHANGED=env.get("CHANGED", ""), LOCK_LAUNCHER=env.get("LOCK_LAUNCHER", ""), JOB=env.get("JOB", ""),
                     FAIL_COPY=env.get("FAIL_COPY", ""), FAIL_PULL=env.get("FAIL_PULL", "")),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout

    def assert_untouched(self, output):
        self.assertNotIn("TASK", output)
        self.assertEqual(self.manifest.read_bytes(), b"{}")
        self.assertFalse(list(self.root.glob("backup-before-sync-*")))
        for relative in self.modules:
            self.assertEqual((self.lab / relative).read_text(), "old")

    def test_auto_skips_unrelated_changes_and_busy_lab(self):
        for change in ("", "scripts/research_probe.py", "scripts/ask_deeter_bakeoff/token.py"):
            output = self.sync("-OnlyIfChanged", CHANGED=change)
            self.assertIn("No Lab changes", output)
            self.assert_untouched(output)
        self.journal.write_text('{"id": 123}')
        output = self.sync("-OnlyIfChanged", success=False, CHANGED=self.modules[0])
        self.assertNotIn("PULL", output)
        self.assert_untouched(output)

    def test_legacy_crash_hooks_only_once_even_if_old_sync_already_pulled_main(self):
        runner = self.lab / "scripts/lab_runner.py"
        current = (ROOT / "scripts/lab_runner.py").read_text(encoding="utf8")
        current = current.replace("if not gpu_free(sample):", "if not custom_gpu_gate(sample):")
        start = current.index('        if note == "crashed"')
        end = current.index('        self._save({"event": event})', start)
        legacy = (current[:start] + current[end:]).replace('        run["exit_code"] = code\n', '')
        runner.write_bytes(legacy.replace("\n", "\r\n").encode())
        self.assertIn("TASK START", self.sync("-OnlyIfChanged"))
        self.assertEqual(current.replace("\n", "\r\n").encode(), runner.read_bytes())
        self.assertIn("No Lab changes", self.sync("-OnlyIfChanged"))
        self.assertEqual("upstream", (self.lab / "core/chat/lab_crash.py").read_text())
        backup, = self.root.glob("backup-before-sync-*")
        self.assertEqual(legacy, (backup / "lab-v2/scripts/lab_runner.py").read_text())

    def test_upgrade_evidence_keeps_custom_gate_and_records_verified_revision(self):
        runner = self.lab / "scripts/lab_runner.py"
        current = (ROOT / "scripts/lab_runner.py").read_text(encoding="utf8").replace("gpu_free(sample)", "custom_gate(sample)")
        legacy = current.replace(" or lab_evidence.outgoing(self)", "")
        legacy = "".join(line for line in legacy.splitlines(True) if "lab_evidence" not in line)
        runner.write_bytes(legacy.encode())
        self.assertIn("TASK START", self.sync("-OnlyIfChanged"))
        self.assertEqual(current, runner.read_text(encoding="utf8"))
        self.assertEqual("b" * 40, (self.lab / "lab-revision.txt").read_text())
        self.assertIn("No Lab changes", self.sync("-OnlyIfChanged"))

    def test_unrecognized_runner_stays_untouched(self):
        runner = self.lab / "scripts/lab_runner.py"
        runner.write_text("# local")
        self.assert_untouched(self.sync(success=False))
        self.assertEqual("# local", runner.read_text())

    def test_auto_updates_only_lab_files_and_retries_failed_validation(self):
        change = "scripts/calcium_bakeoff/models.py"
        source = self.repo / change
        source.unlink()
        self.assert_untouched(self.sync("-OnlyIfChanged", success=False, CHANGED=change))
        pending = self.root / ".lab-sync-pending"
        self.assertEqual(pending.read_text(), "a" * 40)
        source.write_text("fixed")
        output = self.sync("-OnlyIfChanged", CHANGED=change)
        self.assertIn("TASK START", output)
        self.assertFalse(pending.exists())
        self.assertEqual((self.lab / change).read_text(), "fixed")
        self.assertEqual((self.lab / "scripts/research_probe.py").read_text(), "old")
        backup, = self.root.glob("backup-before-sync-*")
        self.assertEqual((backup / "p24.py").read_bytes(), self.original)

    def test_backup_allowlist_and_restart(self):
        self.journal.write_text(json.dumps({"event": {"state": "completed"}}))
        output = self.sync()
        self.assertIn("PULL", output)
        self.assertLess(output.index("TASK STOP"), output.index("TASK START"))
        backup, = self.root.glob("backup-before-sync-*")
        self.assertRegex(backup.name, r"^backup-before-sync-\d{8}-\d{6}$")
        for relative in self.modules:
            self.assertEqual((backup / "lab-v2" / relative).read_text(), "old")
            self.assertEqual((self.lab / relative).read_text(), "upstream")
        for name in PROTECTED:
            self.assertEqual((self.lab / name).read_text(), "local")
        self.assertFalse((backup / "lab-v2/device.token").exists())
        self.assertEqual((backup / "lab-v2/manifest.json").read_bytes(), b"{}")
        self.assertEqual((backup / "p24.py").read_bytes(), self.original)
        self.assertEqual((self.lab / "core/chat/local.py").read_bytes(), b"# local\r\n")
        expected = {p.relative_to(self.lab).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in self.lab.rglob("*.py")}
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")), expected)
        updated = self.launcher.read_bytes()
        self.assertEqual(ast.literal_eval(ast.parse(updated).body[0].value), expected)
        self.assertEqual(updated, self.original.replace(b"{'old': 'hash'}", self.manifest.read_bytes()))
        self.assertEqual({p.name for p in (self.lab / PACKAGES[0]).iterdir()}, {"models.py", "run_bakeoff.py"})

    def test_file_preview_uses_script_checkout(self):
        result = subprocess.run(
            [SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPT), "-CompanionRoot", str(self.root), "-WhatIf"],
            cwd=self.root, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("hardware probe", result.stdout)
        self.assert_untouched(result.stdout)

    def test_dry_run(self):
        output = self.sync("-WhatIf")
        self.assertNotIn("PULL", output)
        self.assert_untouched(output)
        self.assertEqual(self.launcher.read_bytes(), self.original)

    def test_missing_or_ambiguous_pins_stop_before_pull(self):
        for content in (b"# PINNED = {}", b"PINNED = {}\nPINNED = {}\n", b"PINNED = {\n}\n"):
            self.launcher.write_bytes(content)
            output = self.sync(success=False)
            self.assertNotIn("PULL", output)
            self.assert_untouched(output)
            self.assertEqual(self.launcher.read_bytes(), content)

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_locked_launcher_restores_manifest_and_modules(self):
        output = self.sync(success=False, LOCK_LAUNCHER="yes")
        self.assertIn("TASK START", output)
        self.assertEqual(self.launcher.read_bytes(), self.original)
        self.assertEqual(self.manifest.read_bytes(), b"{}")
        for relative in self.modules:
            self.assertEqual((self.lab / relative).read_text(), "old")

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
        probe = "scripts/research_probe.py"
        installed = (self.lab / probe).read_bytes()
        self.assertEqual(installed, (ROOT / probe).read_bytes())
        pins = ast.literal_eval(ast.parse(self.launcher.read_bytes()).body[0].value)
        self.assertEqual(pins[probe], hashlib.sha256(installed).hexdigest())
        for package in PACKAGES:
            for module in (ROOT / package).glob("*.py"):
                self.assertEqual((self.lab / package / module.name).read_bytes(), module.read_bytes())
