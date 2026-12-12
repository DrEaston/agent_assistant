"""A live Duet lease is never taken back over a credit reading (Studio #172)."""

import time
import unittest
from unittest import mock

from core.chat import lanes
from tests.test_studio_163 import Studio163AutomaticDuetTests as _Base


class Studio172LiveLeaseTests(unittest.TestCase):
    setUp, tearDown = _Base.setUp, _Base.tearDown
    report, current_credit, pick = _Base.report, _Base.current_credit, _Base.pick

    def claimed(self, title="Live"):
        self.current_credit()
        report = self.report(title)
        self.assertEqual(self.pick([report]), 1)
        row = self.builds.duet_claim("duet-worker-1")
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "working")
        return report, row

    def test_studio_172_live_lease_survives_unknown_credit(self):
        for reading in ("unavailable", "stale", "missing", "error"):
            with self.subTest(reading=reading):
                report, row = self.claimed(reading)
                if reading == "unavailable":
                    self.current_credit(availability="unavailable")
                elif reading == "stale":
                    self.db.connect().execute("DELETE FROM usage_snapshots")
                    self.db._commit()
                    self.current_credit(observed_at=time.time() - 2 * 86400)
                elif reading == "missing":
                    self.db.connect().execute("DELETE FROM usage_snapshots")
                    self.db._commit()
                broken = mock.patch("core.usage_monitor.UsageMonitor.current", side_effect=RuntimeError("down"))
                if reading == "error":
                    broken.start()
                try:
                    self.assertFalse(self.builds.duet_available(1))
                    self.assertEqual(self.builds.recover_duet(1), [])
                    self.assertEqual(self.pick([]), 0)
                finally:
                    if reading == "error":
                        broken.stop()
                kept = self.builds._row(row["id"])
                self.assertEqual((kept["status"], kept["builder_lane"], kept["claimed_by_worker"]),
                                 ("working", lanes.CLAUDE_DUET, "duet-worker-1"))
                self.assertEqual(kept["lease_token"], row["lease_token"])
                self.assertEqual(self.studio.builder_lane(report["id"]), lanes.CLAUDE_DUET)
                self.assertTrue(self.builds.duet_renew(row["id"], row["lease_token"], "duet-worker-1"))
                self.builds._set(row["id"], status="replied")

    def test_studio_172_expired_lease_still_comes_back(self):
        _report, row = self.claimed()
        self.current_credit(availability="unavailable")
        self.builds._set(row["id"], lease_until=time.time() - 1)
        self.assertEqual(self.builds.recover_duet(1), [row["id"]])
        back = self.builds._row(row["id"])
        self.assertEqual((back["status"], back["claimed_by_worker"], back["lease_token"]), ("queued", "", ""))
        self.assertNotEqual(back["builder_lane"], lanes.CLAUDE_DUET)

    def test_studio_172_unknown_credit_refuses_new_claims_but_returns_held_lease(self):
        _report, row = self.claimed()
        self.current_credit(availability="unavailable")
        again = self.builds.duet_claim("duet-worker-1")
        self.assertEqual(again["id"], row["id"])
        self.assertIsNone(self.builds.duet_claim("duet-worker-2"))

        other = self.report("Queued for Duet")
        self.studio.set_builder_lane(other["id"], lanes.CLAUDE_DUET)
        self.builds.start(self.chats.create("Queued")["id"], "work", report_id=other["id"])
        self.assertIsNone(self.builds.duet_claim("duet-worker-3"))


if __name__ == "__main__":
    unittest.main()
