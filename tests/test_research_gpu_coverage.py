"""Synthetic Windows counters for the one-shot research diagnostic."""

import ctypes
import subprocess
import unittest
from unittest.mock import Mock, patch

from scripts import check_research_gpu as gpu


TARGET = "luid_0x000000ab_0x000000cd_phys_0"
OTHER = "luid_0x00000000_0x00000001_phys_0"
BUS = "0000:02:00.0"


def counters(adapter=TARGET, allocated=True, active=True, copying=False):
    rows = []
    for tick in (101, 102):
        time = (11644473600 + tick) * 10_000_000
        rows.append(f"{time},{adapter},dedicated usage,2097152,0")
        for pid in (72341, 92822):
            instance = f"{time},pid_{pid}_{adapter}"
            rows.append(f"{instance},dedicated usage,{int(allocated and pid == 72341)},0")
            rows.append(f"{instance},shared usage,{int(allocated and pid == 92822)},0")
            rows.append(f"{instance}_eng_0_engtype_3d,running time,{tick if active else 101},0")
            rows.append(f"{instance}_eng_1_engtype_copy,running time,{tick if copying else 10},0")
    return rows


class GPUCoverage(unittest.TestCase):
    def observe(self, rows, pids=frozenset(), latest=None, end=103):
        sample = BUS, 3, pids
        order = []

        def snapshot():
            order.append("snapshot")
            return sample if len(order) == 1 or latest is None else latest

        def read():
            order.append("counters")
            return "\n".join(rows)

        def resolve(bus):
            self.assertEqual(BUS, bus)
            self.assertEqual(["snapshot", "counters", "snapshot"], order)
            return TARGET

        with patch.object(gpu, "_snapshot", snapshot), patch.object(gpu, "_counters", read), \
                patch.object(gpu, "_adapter", resolve), patch.object(gpu.time, "time", side_effect=[100, end]):
            return gpu.check()

    def test_resolve_physical_adapter_after_observation(self):
        driver = Mock()
        driver.cuInit.return_value = driver.cuDeviceGetByPCIBusId.return_value = 0

        def identify(parts, mask, device):
            parts[:] = (0xcd, 0xab)
            ctypes.cast(mask, ctypes.POINTER(ctypes.c_uint))[0] = node
            return 0

        driver.cuDeviceGetLuid.side_effect = identify
        with patch.dict("os.environ", SystemRoot="system"), \
                patch.object(ctypes, "WinDLL", return_value=driver, create=True):
            node = 1
            self.assertEqual(TARGET, gpu._adapter(BUS))
            self.assertEqual(BUS.encode(), driver.cuDeviceGetByPCIBusId.call_args.args[1])
            for node in (0, 2, 3):
                with self.assertRaises(ValueError):
                    gpu._adapter(BUS)

    def test_equal_totals_do_not_hide_different_processes(self):
        result = self.observe(counters() + counters(OTHER), {"72341", "89345"})
        self.assertEqual({
            "gpu": "busy", "windows_memory_users": 2, "nvidia_processes": 2,
            "windows_only": 1, "nvidia_only": 1, "engines_observed": 2, "engines_active": 1,
            "active_users": 2, "active_outside_nvidia": 1,
            "nvidia_used_mib": 3, "windows_dedicated_mib": 2,
        }, result)

    def test_activity_outside_compute_list_even_without_allocations(self):
        rows = counters(allocated=False, copying=True)
        result = self.observe(rows)
        self.assertEqual(result["windows_only"], 0)
        self.assertEqual(result["engines_active"], 2)
        self.assertEqual(result["active_users"], 2)
        self.assertEqual(result["active_outside_nvidia"], 2)
        self.assertEqual(result["gpu"], "busy")
        self.assertEqual(self.observe(rows, {"72341", "92822"})["active_outside_nvidia"], 0)

    def test_no_positive_clearance_even_when_quiet(self):
        result = self.observe(counters(allocated=False, active=False) + counters(OTHER))
        self.assertEqual("unknown", result["gpu"])
        self.assertEqual(0, result["engines_active"])
        self.assertEqual(0, result["windows_memory_users"])
        self.assertEqual("busy", self.observe(counters(allocated=False))["gpu"])
        self.assertEqual("busy", self.observe(counters(active=False))["gpu"])
        self.assertEqual("busy", self.observe(counters(allocated=False, active=False), {"1"})["gpu"])

    def test_reject_incomplete_or_unstable_counters(self):
        rows = counters()
        for invalid in ([], counters(OTHER), rows[1:], rows[:-1], rows + rows[:1],
                        rows + ["bad"], rows + counters(TARGET[:-1] + "1"),
                        [r for r in rows if "shared usage" not in r],
                        [r for r in rows if "eng_0" not in r],
                        [r for r in rows if "pid_72341" not in r or "eng_1" not in r],
                        [*rows[:-1], rows[-1][:-1] + "1"],
                        [*rows[:-1], rows[-1].replace("copy", "3d")],
                        [*rows[:-1], rows[-1].replace(",10,0", ",9,0")]):
            self.assertEqual({"gpu": "unknown"}, self.observe(invalid))
        for end in (99, 101, 115):
            self.assertEqual({"gpu": "unknown"}, self.observe(rows, end=end))
        for latest in [("0000:03:00.0", 3, set()), (BUS, 3, {"99"})]:
            self.assertEqual({"gpu": "unknown"}, self.observe(rows, latest=latest))

    def test_single_nvidia_adapter_and_process_list(self):
        row = "0000" + BUS + ", 5"
        pid = "0000" + BUS + ", 938"
        with patch.object(gpu, "_nvidia", side_effect=[row, pid]):
            self.assertEqual((BUS, 5, {"938"}), gpu._snapshot())
        for response in ([row + "\n" + row], ["N/A"], [row, pid + "\n" + pid],
                         [row, pid.replace("02:", "03:")], [row, "bad"]):
            with patch.object(gpu, "_nvidia", side_effect=response):
                self.assertEqual({"gpu": "unknown"}, gpu.check())
        for failure in (OSError("private"), subprocess.TimeoutExpired("private", 1)):
            with patch.object(gpu, "_snapshot", side_effect=failure):
                self.assertEqual({"gpu": "unknown"}, gpu.check())
