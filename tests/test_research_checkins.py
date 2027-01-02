"""Studio #405 & #513: measurements are advisory, isolated, short lived, and distinguish desktop GPU clients."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from core.chat.research import ResearchMonitor
from scripts.research_probe import gpu_sample

TARGET = "luid_0x00000000_0x00010ec4_phys_0"
OTHER = "luid_0x00000000_0x00012460_phys_0"
MIB = 1024 * 1024


def gpu_xml(*, free=23280, total=24576, temp=34, util=15, mem_util=4, dm="WDDM",
            pci="220410DE", procs=(("101", "C+G", "N/A"), ("102", "C+G", "N/A")), raw_procs=None):
    if raw_procs is None:
        inner = "".join(
            f"<process_info><pid>{pid}</pid><type>{role}</type><used_memory>{mem}</used_memory></process_info>"
            for pid, role, mem in procs
        )
    else:
        inner = raw_procs
    return (
        "<nvidia_smi_log><gpu>"
        f"<pci><pci_device_id>{pci}</pci_device_id></pci>"
        f"<driver_model><current_dm>{dm}</current_dm></driver_model>"
        f"<fb_memory_usage><total>{total} MiB</total><free>{free} MiB</free></fb_memory_usage>"
        f"<utilization><gpu_util>{util} %</gpu_util><memory_util>{mem_util} %</memory_util></utilization>"
        f"<temperature><gpu_temp>{temp} C</gpu_temp></temperature>"
        f"<processes>{inner}</processes>"
        "</gpu></nvidia_smi_log>"
    )


def counter_row(pid, size_bytes, adapter=TARGET, status=0, at=100):
    ticks = (11644473600 + at) * 10_000_000
    return f"pid_{pid}_{adapter},{size_bytes},{status},{ticks}\n"


class ResearchCheckins(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.monitor = ResearchMonitor(lambda: self.now)
        self.exchange = self.monitor.exchange
        self.view = self.monitor.view
        self.lease = self.exchange(1, "a", "a", {})["research_probe"]
        self.event = dict(lease=self.lease, cpu=50, ram=512, vram=1024, gpu="clear", pid=123)

    def test_owner_device_and_replacement(self):
        for owner, device, pinned in [(1, "b", "a"), (1, "a", None), (1, "a", "b")]:
            self.assertEqual({}, self.exchange(owner, device, pinned, self.event))
        self.exchange(2, "a", "a", self.event)
        self.assertEqual("Waiting for a GPU reading.", self.view(2, "a")["gpu"])
        self.assertEqual("Waiting for a GPU reading.", self.view(1, "a")["gpu"])
        self.exchange(1, "a", "a", self.event)
        self.assertIn("1024", self.view(1, "a")["gpu"])
        self.assertEqual("Unknown", self.view(1, "b")["cpu"])
        self.assertEqual("Unknown", self.view(1, None)["cpu"])
        self.assertNotIn("123", str(self.view(1, "a")))

    def test_replay_and_expiry_are_measured_from_issue(self):
        self.now += 9
        self.exchange(1, "a", "a", dict(self.event, gpu="busy"))
        self.exchange(1, "a", "a", self.event)
        self.assertEqual(
            "GPU check blocked. This reading can't distinguish graphics from compute (1024 MiB VRAM free)",
            self.view(1, "a")["gpu"],
        )
        self.now += 16
        self.assertEqual("Unknown", self.view(1, "a")["cpu"])
        self.assertEqual("GPU reading expired. Waiting for a fresh sample.", self.view(1, "a")["gpu"])

    def test_idle_polling_keeps_display_fresh_until_polling_stops(self):
        poll, probe = 5, 2.5
        self.now += probe + poll
        self.assertEqual({}, self.exchange(1, "a", "a", self.event))

        def advance(seconds):
            for _ in range(int(seconds * 2)):
                self.now += 0.5
                self.assertEqual("50% free, 512 MiB RAM available", self.view(1, "a")["cpu"])

        for _ in range(3):
            advance(poll)
            lease = self.exchange(1, "a", "a", {})["research_probe"]
            advance(probe + poll)
            self.assertEqual({}, self.exchange(1, "a", "a", dict(self.event, lease=lease)))
            self.assertEqual(7, self.view(1, "a")["sample_age"])

        advance(25 - probe - poll - 0.5)
        self.now += 0.5
        self.assertEqual("Unknown", self.view(1, "a")["cpu"])
        self.assertNotIn("sample_age", self.view(1, "a"))

    def test_late_and_invalid(self):
        self.now += 15
        token = self.exchange(1, "a", "a", self.event)["research_probe"]
        self.assertNotEqual(token, self.lease)
        self.assertEqual("Unknown", self.view(1, "a")["cpu"])
        self.exchange(1, "a", "a", dict(self.event, lease=token, cpu=True, vram="secret"))
        self.assertEqual("Unknown", self.view(1, "a")["cpu"])
        self.assertEqual("GPU check incomplete", self.view(1, "a")["gpu"])

    @patch("scripts.research_probe.time.time", return_value=100)
    def test_normal_windows_desktop_clients_report_clear_with_metrics(self, _clock):
        rows = (
            counter_row(101, 200 * MIB)
            + counter_row(102, 0)
            + counter_row(102, 0, adapter=OTHER)
            + counter_row(4, 4 * MIB)
            + counter_row(1740, 26 * MIB)
        )
        event = gpu_sample(lambda: gpu_xml(), lambda: rows, lambda _pci: TARGET)
        self.assertEqual({
            "gpu": "clear", "reason": "ready",
            "vram": 23280, "vram_total": 24576,
            "gpu_util": 15, "memory_util": 4, "temp_c": 34,
            "desktop_clients": 2, "competing": 0,
        }, event)
        self.exchange(1, "a", "a", dict(event, lease=self.lease))
        self.assertEqual(
            "Desktop graphics present. No competing workload detected (15% GPU load, 23280 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )
        for leaked in ("101", "102", "1740", TARGET):
            self.assertNotIn(leaked, str(self.view(1, "a")))

    @patch("scripts.research_probe.time.time", return_value=100)
    def test_graphics_spike_clears_on_next_sample_and_expires(self, _clock):
        rows = counter_row(101, 1536 * MIB) + counter_row(102, 0)
        lease = self.lease
        for load in (26, 25):
            sample = gpu_sample(lambda: gpu_xml(util=load), lambda: rows, lambda _: TARGET)
            self.exchange(1, "a", "a", dict(sample, lease=lease))
            message = self.view(1, "a")["gpu"]
            self.assertIn("No competing workload detected", message)
            self.assertIn(f"{load}% GPU load", message)
            if load == 26:
                self.assertIn("exceeded 25% in this sample", message)
                self.now += 10
                lease = self.exchange(1, "a", "a", {})["research_probe"]
            else:
                self.assertIn("Desktop graphics present", message)
                self.assertNotIn("Blocked", message)
        self.now += 25
        self.assertEqual("GPU reading expired. Waiting for a fresh sample.", self.view(1, "a")["gpu"])

    def test_old_or_invalid_client_counts_do_not_identify_a_compute_process(self):
        lease = self.lease
        for counts in ({}, {"compute_clients": True}, {"compute_clients": 2}, {"compute_clients": "private"}):
            self.exchange(1, "a", "a", dict(lease=lease, gpu="busy", reason="clients", competing=1, **counts))
            self.assertEqual("Blocked: possible competing GPU workload", self.view(1, "a")["gpu"])
            self.now += 10
            lease = self.exchange(1, "a", "a", {})["research_probe"]

    @patch("scripts.research_probe.time.time", return_value=100)
    def test_safety_limits_and_block_reasons(self, _clock):
        desktop = counter_row(101, 100 * MIB) + counter_row(102, 50 * MIB)

        # 1. Pure compute ("C") process always blocks regardless of VRAM size.
        compute = gpu_sample(
            lambda: gpu_xml(procs=(("101", "C+G", "N/A"), ("200", "C", "N/A"))),
            lambda: counter_row(101, 100 * MIB) + counter_row(200, 10 * MIB),
            lambda _pci: TARGET,
        )
        self.assertEqual(("busy", "clients", 1), (compute["gpu"], compute["reason"], compute["competing"]))
        self.exchange(1, "a", "a", dict(compute, lease=self.lease))
        self.assertEqual(
            "Blocked: 1 GPU compute process detected (15% GPU load, 23280 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )

        # 2. Mixed C+G process exceeding 1536 MiB counts as competing.
        heavy = gpu_sample(
            lambda: gpu_xml(),
            lambda: counter_row(101, 1537 * MIB) + counter_row(102, 50 * MIB),
            lambda _pci: TARGET,
        )
        self.assertEqual(("busy", "clients", 1), (heavy["gpu"], heavy["reason"], heavy["competing"]))
        self.now += 10
        lease = self.exchange(1, "a", "a", {})["research_probe"]
        self.exchange(1, "a", "a", dict(heavy, lease=lease))
        self.assertEqual(
            "Blocked: a graphics app has a large GPU memory allocation (15% GPU load, 23280 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )

        # 3. Temperature > 82 C blocks as hot.
        hot = gpu_sample(lambda: gpu_xml(temp=83), lambda: desktop, lambda _pci: TARGET)
        self.assertEqual(("busy", "hot"), (hot["gpu"], hot["reason"]))
        self.now += 10
        lease = self.exchange(1, "a", "a", {})["research_probe"]
        self.exchange(1, "a", "a", dict(hot, lease=lease))
        self.assertEqual(
            "Blocked: GPU temperature above 82 °C (15% GPU load, 23280 MiB VRAM free, 83 °C)",
            self.view(1, "a")["gpu"],
        )

        # 4. Free VRAM < 20480 MiB blocks as memory.
        low_mem = gpu_sample(lambda: gpu_xml(free=20479), lambda: desktop, lambda _pci: TARGET)
        self.assertEqual(("busy", "memory"), (low_mem["gpu"], low_mem["reason"]))
        self.now += 10
        lease = self.exchange(1, "a", "a", {})["research_probe"]
        self.exchange(1, "a", "a", dict(low_mem, lease=lease))
        self.assertEqual(
            "Blocked: low free VRAM (15% GPU load, 20479 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )

        # 5. GPU or memory utilization > 25% blocks as activity.
        for util, mem_util in ((26, 4), (10, 26)):
            active = gpu_sample(
                lambda u=util, m=mem_util: gpu_xml(util=u, mem_util=m),
                lambda: desktop,
                lambda _pci: TARGET,
            )
            self.assertEqual(("busy", "activity"), (active["gpu"], active["reason"]))
        self.now += 10
        lease = self.exchange(1, "a", "a", {})["research_probe"]
        self.exchange(1, "a", "a", dict(active, lease=lease))
        self.assertEqual(
            "Blocked: GPU or memory load exceeded 25% in this sample. No competing workload detected "
            "(10% GPU load, 26% memory load, 23280 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )

    @patch("scripts.research_probe.time.time", return_value=100)
    def test_counter_and_xml_failures_fail_closed(self, clock):
        # Malformed / missing XML fails closed.
        for bad_xml in ("", "<bad", "<nvidia_smi_log/>", gpu_xml(raw_procs="Not Supported"),
                        gpu_xml(procs=(("101", "C+G", "N/A"), ("101", "C+G", "N/A"))),
                        gpu_xml(temp=0), gpu_xml(free=0)):
            with self.subTest(bad_xml=bad_xml[:40]):
                self.assertEqual("unknown", gpu_sample(lambda x=bad_xml: x, lambda: "", lambda _pci: TARGET)["gpu"])

        # Counter errors fail closed on desktop clients while preserving telemetry metrics.
        valid = counter_row(101, 100 * MIB) + counter_row(102, 50 * MIB)
        for bad_rows in (
            "",
            counter_row(101, 100 * MIB, status=1),
            counter_row(101, 100 * MIB, at=98),
            counter_row(101, 100 * MIB, at=102),
            valid + counter_row(101, 100 * MIB),
            valid + counter_row(999, 65 * MIB),  # unmatched non-OS allocation > 64 MiB
            valid + "bad",
            counter_row(101, 100 * MIB, adapter=OTHER),  # target adapter missing
        ):
            with self.subTest(bad_rows=bad_rows):
                sample = gpu_sample(lambda: gpu_xml(), lambda r=bad_rows: r, lambda _pci: TARGET)
                self.assertEqual(("unknown", "unknown", 23280), (sample["gpu"], sample["reason"], sample["vram"]))

        def missing():
            raise OSError("counter error")

        failed = gpu_sample(lambda: gpu_xml(), missing, lambda _pci: TARGET)
        self.assertEqual(("unknown", "unknown", 23280), (failed["gpu"], failed["reason"], failed["vram"]))
        self.exchange(1, "a", "a", dict(failed, lease=self.lease))
        self.assertEqual(
            "GPU check incomplete (15% GPU load, 23280 MiB VRAM free, 34 °C)",
            self.view(1, "a")["gpu"],
        )

        # Even if counters fail, an explicit pure compute app or high temp still reports busy.
        compute_no_counters = gpu_sample(
            lambda: gpu_xml(procs=(("200", "C", "N/A"),)), missing, lambda _pci: TARGET
        )
        self.assertEqual(("busy", "clients", 1),
                         (compute_no_counters["gpu"], compute_no_counters["reason"], compute_no_counters["competing"]))

        # Stale probe duration (> 10s) fails closed.
        clock.side_effect = [89, 100]
        self.assertEqual("unknown", gpu_sample(lambda: gpu_xml(), lambda: valid, lambda _pci: TARGET)["gpu"])

    def test_non_wddm_numeric_xml_memory_without_windows_counters(self):
        # On TCC/Linux with numeric MiB in XML, Windows PDH counters are not called.
        def should_not_run():
            raise AssertionError("Windows counters should not be called")

        event = gpu_sample(
            lambda: gpu_xml(dm="TCC", procs=(("101", "C+G", "256 MiB"),)),
            should_not_run,
            lambda _pci: None,
        )
        self.assertEqual(("clear", "ready", 1, 0),
                         (event["gpu"], event["reason"], event["desktop_clients"], event["competing"]))

    def test_idle_wait_round_trip(self):
        with patch.object(sys, "path", [str(Path("scripts").resolve()), *sys.path]):
            from scripts import ask_deeter_companion as companion
            with patch.object(companion, "post", side_effect=[{"research_probe": self.lease}, {}]) as post, \
                    patch("research_probe.sample", return_value=self.event) as sample:
                pending = {}
                for _ in range(2):
                    self.assertFalse(companion.work_once("url", "token", "model", "proof", research=pending))
                sample.assert_called_once_with(self.lease)
                self.assertEqual(self.event, post.call_args.args[3]["research"])
                self.assertEqual({}, pending)

    def test_routes_bind_measurement_to_authenticated_identity(self):
        from core.chat import routes
        with patch("core.chat.research.monitor", self.monitor), \
                patch.object(routes, "_ask_companion"), \
                patch.object(routes, "_ask_companion_lanes", return_value="a") as lane, \
                patch.object(routes, "_ask_companion_auth") as auth:
            auth.return_value = {"user_id": 1, "worker_id": "b"}
            body = dict(research_version=1, research=self.event, worker_id="a", wait_seconds=0)
            routes.ask_companion_wait(body, "test")
            self.assertEqual("Unknown", routes.research_view(1)["cpu"])
            auth.return_value["worker_id"] = "a"
            routes.ask_companion_heartbeat(body, "test")
            self.assertIn("512", routes.research_view(1)["cpu"])
            lane.assert_called_with("bertha", 1)
            lane.return_value = None
            self.assertEqual("Unknown", routes.research_view(1)["cpu"])
