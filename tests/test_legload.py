"""Sprint / Intensity Load Score v1 (apps/trainer/legload.py)."""

import unittest

import base64, json, zlib

from apps.trainer import capstone_v13, legload
from tests.test_capstone import stream


class LegLoadTests(unittest.TestCase):
    def test_many_short_strides_outweigh_one_long_easyish_effort(self):
        strides = capstone_v13.find_efforts(*stream([(3000, 2.8)] + [(20, 5.3), (60, 2.2)] * 10))[0]
        steady = [{"seconds": 170, "avg_mps": 3.9, "kind": "rep"}]
        self.assertEqual(legload.score(strides, 2.8)["hard_efforts"], 10)
        self.assertGreater(legload.score(strides, 2.8)["leg_load"], legload.score(steady, 2.8)["leg_load"])

    def test_faster_counts_more_and_slower_than_easy_counts_nothing(self):
        slow, fast = {"seconds": 30, "avg_mps": 4.0}, {"seconds": 30, "avg_mps": 5.0}
        self.assertGreater(legload.effort_load(fast, 2.8), legload.effort_load(slow, 2.8))
        self.assertEqual(legload.effort_load({"seconds": 30, "avg_mps": 2.5}, 2.8), 0)
        self.assertEqual(legload.effort_load(fast, None), 0)

    def test_uphill_effort_counts_at_its_flat_equivalent(self):
        flat = {"seconds": 20, "avg_mps": 3.6}
        hill = dict(flat, grade=8.0)
        downhill = dict(flat, grade=-8.0)
        self.assertGreater(legload.effort_load(hill, 2.8), legload.effort_load(flat, 2.8))
        self.assertEqual(legload.effort_load(downhill, 2.8), legload.effort_load(flat, 2.8))

    def test_long_efforts_are_endurance_not_leg_load(self):
        out = legload.score([{"seconds": 1200, "avg_mps": 4.5}, {"seconds": 20, "avg_mps": 5.3}], 2.8)
        self.assertEqual((out["hard_efforts"], out["hard_seconds"], out["peak_seconds"]), (1, 20, 20))
        self.assertEqual(legload.score([], 2.8)["leg_load"], 0)

    def test_high_needs_history_and_a_clear_jump(self):
        self.assertFalse(legload.is_high(100, [10, 12]))
        self.assertTrue(legload.is_high(100, [10, 12, 14, 0]))
        self.assertFalse(legload.is_high(15, [10, 12, 14]))

    def test_real_run_uses_its_elevation(self):
        times, speeds, dists = stream([(600, 2.8)] + [(20, 5.3), (60, 2.2)] * 4)

        def packed(alts):
            s = {"t": times, "v": [round(v * 100) for v in speeds], "d": [round(d * 10) for d in dists],
                 "a": [round(a * 10) for a in alts]}
            return base64.b64encode(zlib.compress(json.dumps(s).encode())).decode()

        flat = legload.score_run(packed([100.0] * len(times)), 2.8)
        climb = legload.score_run(packed([100.0 + 0.08 * d for d in dists]), 2.8)
        self.assertEqual(flat["hard_efforts"], climb["hard_efforts"])
        self.assertGreater(climb["leg_load"], flat["leg_load"])
        self.assertIsNone(legload.score_run("", 2.8))


if __name__ == "__main__":
    unittest.main()
