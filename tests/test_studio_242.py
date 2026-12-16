"""Regression coverage for Studio #242's threshold increase after a worse race."""

import unittest
from datetime import date

from apps.trainer import speed


class Studio242ThresholdTests(unittest.TestCase):
    def test_studio_242_does_not_fit_a_race_against_its_own_short_segment(self):
        race_day = date(2026, 12, 12)
        efforts = [
            {"m": 5000, "t": 1078, "day": race_day, "src": "run", "activity_id": "race"},
            {"m": 2092, "t": 435, "day": race_day, "src": "run", "activity_id": "race"},
        ]

        cs, reserve, how = speed.estimate(efforts)

        self.assertEqual(cs, round((5000 - speed.TYPICAL_D_PRIME) / 1078, 3))
        self.assertEqual(reserve, speed.TYPICAL_D_PRIME)
        self.assertEqual(how, "from your 5K on Dec 12")

    def test_studio_242_still_uses_an_independent_short_effort(self):
        efforts = [
            {"m": 5000, "t": 1078, "day": date(2026, 12, 12), "src": "run", "activity_id": "race"},
            {"m": 2092, "t": 435, "day": date(2026, 12, 12), "src": "run", "activity_id": "race"},
            {"m": 1609, "t": 330, "day": date(2026, 10, 25), "src": "run", "activity_id": "older"},
        ]

        cs, reserve, how = speed.estimate(efforts)

        expected_cs = round((5000 - 1609) / (1078 - 330), 3)
        self.assertEqual(cs, expected_cs)
        self.assertEqual(reserve, round(1609 - expected_cs * 330))
        self.assertIn("Dec 12 and your mile on Oct 25", how)

