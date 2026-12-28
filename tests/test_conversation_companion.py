import threading
import time
import unittest

from core.conversation import CompanionBroker, CompanionError


class CompanionBrokerTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.broker = CompanionBroker(clock=lambda: self.now[0], wait_seconds=1, evidence_ttl=30)
        self.broker.heartbeat("owner", "laptop", ["gpt-test"], "verified locally")

    def test_turn_is_user_scoped_and_model_verified(self):
        outcome = []
        thread = threading.Thread(target=lambda: outcome.append(
            self.broker.submit("owner", "chatgpt", "gpt-test", [{"role": "user", "text": "hello"}])
        ))
        thread.start()
        job = None
        while not job:
            job = self.broker.claim("owner", "laptop")
            time.sleep(0.001)
        self.assertIsNone(self.broker.claim("other", "laptop"))
        self.broker.complete("owner", "laptop", job["id"],
                             {"provider": "chatgpt", "model": "gpt-test", "text": "bounded", "tools_used": False})
        thread.join()
        self.assertEqual("bounded", outcome[0]["text"])
        self.assertIn("claim_wait", job["stage_ms"])
        self.assertGreater(job["stage_ms"]["context_chars"], 0)

    def test_stale_worker_unknown_model_and_tool_response_fail_closed(self):
        self.now[0] += 31
        self.assertIsNone(self.broker.capability("owner"))
        with self.assertRaises(CompanionError):
            self.broker.submit("owner", "chatgpt", "gpt-test", [])
        self.now[0] = 100
        with self.assertRaises(CompanionError):
            self.broker.submit("owner", "chatgpt", "forged", [])

    def test_worker_identity_cannot_complete_another_users_lease(self):
        outcome = []
        thread = threading.Thread(target=lambda: self._capture(outcome))
        thread.start()
        job = None
        while not job:
            job = self.broker.claim("owner", "laptop")
            time.sleep(0.001)
        with self.assertRaises(CompanionError):
            self.broker.complete("other", "laptop", job["id"],
                                 {"provider": "chatgpt", "model": "gpt-test", "text": "forged"})
        self.broker.complete("owner", "laptop", job["id"],
                             {"provider": "chatgpt", "model": "gpt-test", "text": "ok", "tools_used": False})
        thread.join()
        self.assertEqual("ok", outcome[0]["text"])

    def test_waiting_claim_wakes_as_soon_as_work_is_submitted(self):
        claimed = []
        waiting = threading.Thread(target=lambda: claimed.append(
            self.broker.claim("owner", "laptop", wait_seconds=1)))
        waiting.start()
        time.sleep(0.01)
        outcome = []
        turn = threading.Thread(target=lambda: self._capture(outcome))
        turn.start()
        waiting.join(timeout=0.5)
        self.assertFalse(waiting.is_alive())
        self.assertIsNotNone(claimed[0])
        self.broker.complete("owner", "laptop", claimed[0]["id"],
                             {"provider": "chatgpt", "model": "gpt-test", "text": "awake"})
        turn.join()
        self.assertEqual("awake", outcome[0]["text"])

    def _capture(self, outcome):
        outcome.append(self.broker.submit("owner", "chatgpt", "gpt-test", [{"role": "user", "text": "hi"}]))


if __name__ == "__main__":
    unittest.main()


class PinnedLaneTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.broker = CompanionBroker(clock=lambda: self.now[0], wait_seconds=1, evidence_ttl=30)

    def _submit(self, outcome, **kw):
        t = threading.Thread(target=lambda: outcome.append(self.broker.submit(
            "owner", "bertha", "gpt-test", [{"role": "user", "text": "hi"}],
            heartbeat_provider="chatgpt", **kw)))
        t.start()
        return t

    def test_alternating_heartbeats_cannot_hijack_pinned_turn(self):
        self.broker.heartbeat("owner", "device-1", ["gpt-test"], "ok")
        self.broker.heartbeat("owner", "device-2", ["gpt-test"], "ok")
        outcome = []
        t = self._submit(outcome, worker_id="device-1")
        job = None
        while not job:
            self.broker.heartbeat("owner", "device-2", ["gpt-test"], "ok")
            self.assertIsNone(self.broker.claim("owner", "device-2"))
            self.broker.heartbeat("owner", "device-1", ["gpt-test"], "ok")
            job = self.broker.claim("owner", "device-1")
            time.sleep(0.001)
        self.assertEqual("bertha", job["provider"])
        self.assertIsNone(self.broker.claim("owner", "device-1"))  # no duplicate claim
        with self.assertRaises(CompanionError):
            self.broker.complete("owner", "device-2", job["id"],
                                 {"provider": "bertha", "model": "gpt-test", "text": "x"})
        self.broker.complete("owner", "device-1", job["id"],
                             {"provider": "bertha", "model": "gpt-test", "text": "done"})
        t.join()
        self.assertEqual("done", outcome[0]["text"])

    def test_busy_expired_reconnect_and_other_user(self):
        self.broker.heartbeat("owner", "device-1", ["gpt-test"], "ok")
        self.assertFalse(self.broker.busy("owner", "device-1"))
        outcome = []
        t = self._submit(outcome, worker_id="device-1")
        while not self.broker.busy("owner", "device-1"):
            time.sleep(0.001)
        self.assertFalse(self.broker.busy("owner", "device-2"))
        with self.assertRaises(CompanionError):
            self.broker.submit("owner", "bertha", "gpt-test", [], worker_id="device-1",
                               heartbeat_provider="chatgpt")
        job = self.broker.claim("owner", "device-1")
        self.broker.complete("owner", "device-1", job["id"],
                             {"provider": "bertha", "model": "gpt-test", "text": "ok"})
        t.join()
        self.assertFalse(self.broker.busy("owner", "device-1"))
        self.now[0] += 31  # heartbeat expired: no paid or other-device fallback
        self.broker.heartbeat("owner", "device-2", ["gpt-test"], "ok")
        self.assertIsNone(self.broker.capability("owner", "chatgpt", "device-1"))
        with self.assertRaises(CompanionError):
            self.broker.submit("owner", "bertha", "gpt-test", [], worker_id="device-1",
                               heartbeat_provider="chatgpt")
        self.broker.heartbeat("owner", "device-1", ["gpt-new"], "ok")  # reconnect
        self.assertEqual(("gpt-new",), self.broker.capability("owner", "chatgpt", "device-1")["models"])
        self.assertIsNone(self.broker.capability("other", "chatgpt", "device-1"))

    def test_automatic_route_still_uses_newest_device(self):
        self.broker.heartbeat("owner", "device-1", ["gpt-test"], "ok")
        self.now[0] += 1
        self.broker.heartbeat("owner", "device-2", ["gpt-test"], "ok")
        self.assertEqual("device-2", self.broker.capability("owner", "chatgpt")["worker_id"])
