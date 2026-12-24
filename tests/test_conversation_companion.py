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
