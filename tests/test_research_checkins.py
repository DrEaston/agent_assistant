"""Studio #405: measurements are advisory, isolated and short lived."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from core.chat.research import ResearchMonitor
from scripts.research_probe import gpu_sample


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
        self.assertIn("Blocked", self.view(2, "a")["gpu"])
        self.assertIn("Blocked", self.view(1, "a")["gpu"])
        self.exchange(1, "a", "a", self.event)
        self.assertIn("1024", self.view(1, "a")["gpu"])
        self.assertEqual("Unknown", self.view(1, "b")["cpu"])
        self.assertEqual("Unknown", self.view(1, None)["cpu"])
        self.assertNotIn("123", str(self.view(1, "a")))

    def test_replay_and_expiry_are_measured_from_issue(self):
        self.now += 9
        self.exchange(1, "a", "a", dict(self.event, gpu="busy"))
        self.exchange(1, "a", "a", self.event)
        self.assertEqual("Blocked by GPU activity (1024 MiB VRAM free)", self.view(1, "a")["gpu"])
        self.now += 16
        self.assertEqual("Unknown", self.view(1, "a")["cpu"])
        self.assertIn("Blocked", ResearchMonitor().view(1, "a")["gpu"])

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
        self.assertIn("Blocked", self.view(1, "a")["gpu"])

    def test_incomplete_gpu_visibility(self):
        for rows in ("34, 100\n36, [N/A]", "permission denied", None):
            sample = gpu_sample(lambda q: "512" if q.startswith("gpu=") else rows, lambda: "")
            self.assertEqual({"gpu": "unknown"}, sample)
        busy = gpu_sample(lambda q: "512" if q.startswith("gpu=") else "34, 100")
        self.assertEqual({"gpu": "busy", "vram": 512}, busy)
        self.assertEqual("unknown", gpu_sample(lambda q: "10\n20")["gpu"])

    def test_empty_compute_list_shows_memory_without_clearing_gpu(self):
        event = gpu_sample(lambda q: "512" if q.startswith("gpu=") else "")
        self.assertEqual({"gpu": "unknown", "vram": 512}, event)
        self.exchange(1, "a", "a", dict(event, lease=self.lease))
        self.assertEqual("Blocked until GPU use can be verified (512 MiB VRAM free)",
                         self.view(1, "a")["gpu"])
        for free in ("", "0", "-1", "N/A", "10\n20"):
            self.assertEqual({"gpu": "unknown"}, gpu_sample(lambda q: free if q.startswith("gpu=") else ""))

    @patch("scripts.research_probe.time.time", return_value=100)
    def test_windows_confirms_only_activity(self, clock):
        def counter(pid, adapter=1, size=100, status=0, at=100):
            ticks = (11644473600 + at) * 10_000_000
            return f"pid_{pid}_luid_0x00000000_0x0000000{adapter}_phys_0,{size},{status},{ticks}\n"

        def probe(rows, apps="34, [N/A]\n36, N/A"):
            return gpu_sample(lambda q: "512" if q.startswith("gpu=") else apps, lambda: rows)

        first, second = counter(34), counter(36)
        valid = first + second + counter(37) + counter(34, 2, size=0)
        event = probe(valid)
        self.assertEqual({"gpu": "busy", "vram": 512}, event)
        self.exchange(1, "a", "a", dict(event, lease=self.lease))
        self.assertIn("Blocked by GPU activity", self.view(1, "a")["gpu"])
        self.now += 25
        self.assertIn("until", self.view(1, "a")["gpu"])

        for rows in ("", first, first + counter(36, size=0), first + counter(36, status=1),
                     first + counter(36, at=99), first + counter(36, at=101),
                     valid + first, valid + counter(36, 2), first + counter(36, 2), valid + "bad"):
            with self.subTest(rows=rows):
                self.assertEqual({"gpu": "unknown"}, probe(rows))
        for apps in ("34, 0", "34, [N/A]\n34, [N/A]", "0, N/A"):
            self.assertEqual({"gpu": "unknown"}, probe(valid, apps))
        clock.side_effect = [94, 100]
        self.assertEqual({"gpu": "unknown"}, probe(valid))

    def test_windows_counter_failure_stays_blocked(self):
        def missing():
            raise OSError
        self.assertEqual({"gpu": "unknown"}, gpu_sample(
            lambda q: "512" if q.startswith("gpu=") else "34, [N/A]", missing))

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
