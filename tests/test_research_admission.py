"""Local resource adapter tests. All processes and counters are synthetic."""

import ctypes
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from scripts import research_admission as local, research_probe as probe


class Admission(unittest.TestCase):
    def test_local_cpu_and_display_share_validated_readings(self):
        kernel = Mock()

        def read(memory):
            memory[1], memory[2] = 100 << 20, 40 << 20
            return True

        kernel.GlobalMemoryStatusEx.side_effect = read
        with patch.object(ctypes, "windll", Mock(kernel32=kernel), create=True), \
                patch.object(probe.time, "sleep"), patch.object(probe, "_times") as times, \
                patch.object(probe, "gpu_sample", return_value={"gpu": "unknown"}):
            times.side_effect = [(10, 20), (12, 25)] * 2
            self.assertEqual((40, 40), probe.cpu_ram())
            self.assertEqual(probe.sample("lease"), dict(lease="lease", cpu=40, ram=40, gpu="unknown"))
            for end in ((9, 25), (16, 25), (10, 20), (10, 19)):
                times.side_effect = [(10, 20), end]
                self.assertIsNone(probe.cpu_ram())
            times.side_effect = OSError()
            self.assertIsNone(probe.cpu_ram())

    def test_gpu_queries_never_grant_clearance_or_return_process_details(self):
        with patch.object(local, "cpu_ram", return_value=(50, 1024)), \
                patch.object(local, "imaging_activity", return_value=None), \
                patch.object(local, "_nvidia") as query:
            self.assertIsNone(local.measure("abc", "other"))
            self.assertIsNone(local.measure("abc", "cpu").gpu)
            query.assert_not_called()
            for rows, expected in [
                (["2048", "12345\n23456"], (2048, 2)), (["2048", ""], (2048, 0)),
                (["12\n34"], (None, None)), (["N/A"], (None, None)),
                (["2048", "12345\n12345"], (None, None)), (["2048", "bad"], (None, None)),
                (OSError("private"), (None, None)),
            ]:
                query.side_effect = rows
                sample = local.measure("abc", "gpu")
                self.assertEqual((sample.free_vram, sample.gpu.compute_processes), expected)
                self.assertFalse(sample.gpu.idle("abc"))
                self.assertIsNone(sample.gpu.graphics_processes)
                self.assertIsNone(sample.gpu.active_engines)
                self.assertNotIn("12345", repr(sample.gpu))

    def test_imaging_is_positive_only(self):
        with patch.dict(os.environ, SystemRoot="system"), \
                patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(subprocess, "check_output") as query:
            query.return_value = "detected\n"
            self.assertIs(local.imaging_activity(), True)
            self.assertEqual(query.call_args.kwargs["timeout"], 3)
            self.assertEqual(query.call_args.kwargs["stderr"], subprocess.DEVNULL)
            for result in ("", "detected\nprivate", "unknown"):
                query.return_value = result
                self.assertIsNone(local.imaging_activity())
            for error in (OSError(), subprocess.TimeoutExpired("private", 3)):
                query.side_effect = error
                self.assertIsNone(local.imaging_activity())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_fixed_query_matches_only_training_module(self):
        # Stand in for CIM, never inspect a real process during a test.
        fixture = r"""
        function Get-CimInstance {
            [pscustomobject]@{ CommandLine = 'python -m model1.train_other' }
            [pscustomobject]@{ CommandLine = 'python script.py -m model1.train' }
            [pscustomobject]@{ CommandLine = $null }
            EXTRA
        }
        """
        positive = """[pscustomobject]@{ CommandLine = '"C:\\Program Files\\python.exe" -m model1.train "private"' }"""
        for extra, expected in (("", None), (positive, True)):
            command = fixture.replace("EXTRA", extra) + local._IMAGING_QUERY
            with patch.object(local, "_IMAGING_QUERY", command):
                self.assertIs(local.imaging_activity(), expected)
