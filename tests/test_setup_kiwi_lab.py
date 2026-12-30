"""Exercise signed-in setup without running tasks, installing packages or using a GPU."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import setup_kiwi_lab as setup
from scripts.ask_deeter_bakeoff import cases


class KiwiSetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()

    def test_legacy_file_reproduces_defaults_without_repeating_pairs(self):
        path = setup.frozen_training(self.root)
        self.assertEqual(cases.load(path, training=True), cases.load(training=True))
        self.assertEqual(cases.frozen_splits(path), cases.frozen_splits())
        self.assertEqual(setup.frozen_training(self.root), path)
        path.write_bytes(b"other data")
        with self.assertRaises(ValueError):
            setup.frozen_training(self.root)
        self.assertEqual(path.read_bytes(), b"other data")

    def test_busy_journal_blocks_all_actions(self):
        journal = self.root / "Dieter/lab-state/current.json"
        journal.parent.mkdir(parents=True)
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root)), patch.object(setup, "powershell") as ps:
            for state in ({"id": "running"}, {"event": {"state": "completed"}}):
                journal.write_text(json.dumps(state))
                with self.assertRaises(RuntimeError):
                    setup.install()
            ps.assert_not_called()

    def test_cpu_only_and_real_device_outputs(self):
        with patch.object(setup.subprocess, "run") as run:
            run.return_value.stdout = b"Available devices:\r\n  (none)\r\n"
            self.assertFalse(setup.has_cuda("server"))
            run.return_value.stdout = b"Available devices:\r\n  CUDA0: NVIDIA GPU\r\n"
            self.assertTrue(setup.has_cuda("server"))
            with patch.object(setup, "stage_cuda") as stage:
                setup.ensure_cuda(self.root)
                stage.assert_not_called()

    def test_bad_download_never_extracted(self):
        with patch.object(setup.urllib.request, "urlopen", return_value=io.BytesIO(b"wrong")):
            with self.assertRaisesRegex(ValueError, "checksum"):
                setup.stage_cuda(self.root)
        self.assertFalse(list(self.root.glob("*.dll")))

    def test_cuda_rollback_keeps_originals_and_skips_conflicts(self):
        archive = self.root / "runtime.zip"
        with zipfile.ZipFile(archive, "w") as package:
            for name in ("llama-server.exe", "llama-server-impl.dll", "ggml.dll", "ggml-base.dll", "llama.dll"):
                package.writestr(name, b"cpu")
                (self.runtime / name).write_bytes(b"cpu")

        def stage(folder):
            for _, _, members in setup.PACKAGES:
                for name in members:
                    (folder / name).write_bytes(b"cuda")

        existing = self.runtime / "cudart64_12.dll"
        plugin = self.runtime / "ggml-cuda.dll"
        with patch.object(setup, "CPU_SHA", setup.digest(archive)), patch.object(
                setup, "stage_cuda", stage), patch.object(setup, "has_cuda", return_value=False) as probe, patch.object(
                setup, "require_idle") as idle:
            existing.write_bytes(b"local")
            with self.assertRaisesRegex(ValueError, "replace"):
                setup.ensure_cuda(self.root)
            idle.assert_not_called()
            self.assertEqual(existing.read_bytes(), b"local")
            existing.write_bytes(b"cuda")
            with self.assertRaisesRegex(RuntimeError, "see CUDA"):
                setup.ensure_cuda(self.root)
            self.assertEqual(existing.read_bytes(), b"cuda")
            self.assertFalse(plugin.exists())
            idle.side_effect = RuntimeError("busy")
            with self.assertRaisesRegex(RuntimeError, "busy"):
                setup.ensure_cuda(self.root)
            self.assertFalse(plugin.exists())
            idle.side_effect = None
            probe.side_effect = [False, True]
            setup.ensure_cuda(self.root)
            self.assertEqual(plugin.read_bytes(), b"cuda")

    def test_only_legacy_runner_needs_setting_and_preflight_comes_first(self):
        runner = self.root / "Deeter/companion/lab-v2/scripts/lab_runner.py"
        runner.parent.mkdir(parents=True)
        for suffix in ("", ' if self.cases else "builtin"'):
            source = '    data["ask"] = identity(self.cases)' + suffix
            runner.write_text(source)
            with patch.object(setup.Path, "home", return_value=self.root), patch.dict(
                    os.environ, DIETER_KIWI_CASES=""), patch.object(setup, "require_idle"), patch.object(
                    setup, "powershell") as ps, patch.object(setup, "ensure_cuda"), patch.object(
                    setup.subprocess, "check_output", side_effect=["main", "", "rev", "rev"]), patch.object(
                    setup.subprocess, "run") as run:
                setup.install()
                first, second = run.call_args_list
                self.assertIn("scripts.ask_deeter_bakeoff.preflight", first.args[0])
                self.assertTrue(first.kwargs["check"])
                self.assertIn("sync_bertha_lab.ps1", str(second.args[0]))
                path = first.kwargs["env"]["DIETER_KIWI_CASES"]
                if suffix:
                    ps.assert_not_called()
                    self.assertEqual(path, "")
                else:
                    self.assertEqual(ps.call_args.kwargs["KIWI_TRAIN"], path)
                    self.assertTrue(Path(path).is_file())
                self.assertEqual(runner.read_text(), source)
