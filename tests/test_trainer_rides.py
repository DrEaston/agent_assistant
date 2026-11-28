"""Rides (apps/trainer/rides.py): a COROS ride keeps its second-by-second data (power for Zwift), and the ride
page's numbers: normalized power, best power, heart-rate zones, laps, the route coloured by speed."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apps.trainer import coros, fit, rides
from database import Database
from tests.test_trainer_coros import fit_file


class RideTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.user = self.db.create_user("rider@example.com", "Rider", "x", "member")
        self.start = datetime(2026, 11, 28, 22, 0, tzinfo=timezone.utc)

    def add(self, label, **kw):
        run = fit.read(fit_file(self.start, **kw))
        coros.add_to_log(self.db, self.user, label, "", run)
        return run

    def test_a_zwift_ride_keeps_power_and_gets_its_page(self):
        # 3 x 5 minutes at 260 W with 5 minutes at 150 W between, 40 minutes in all, laps on each block
        blocks = lambda s: 260 if 300 <= s % 600 < 600 and s >= 600 else 150
        laps = [(k * 300, 300, 2500) for k in range(8)]
        self.add("ZW1", seconds=2400, sport=2, sub_sport=58, watts=blocks, laps=laps)
        row = self.db.connect().execute("SELECT activity_type, workout_category FROM trainer_imported_workouts").fetchone()
        self.assertEqual((row[0], row[1]), ("VirtualRide", "bike"))
        r = rides.detail(self.db, self.user, "ZW1")
        self.assertTrue(r["virtual"])
        self.assertIsNone(r["map"])                                  # no map for a virtual route
        self.assertEqual(r["power"]["max"], 260)
        self.assertEqual(r["power"]["best5"], 260)
        self.assertGreater(r["power"]["np"], r["power"]["avg"])      # a variable ride costs more than its average
        self.assertEqual(r["cadence"], 85)
        self.assertEqual(len(r["laps"]), 8)
        self.assertEqual({l["watts"] for l in r["laps"]}, {150, 260})
        self.assertTrue(r["chart"]["points"])
        self.assertEqual(sum(z["share"] for z in r["zones"]), 100)

    def test_an_outdoor_ride_gets_a_speed_map(self):
        self.add("OUT", seconds=1800, sport=2)
        r = rides.detail(self.db, self.user, "OUT")
        self.assertFalse(r["virtual"])
        self.assertIsNone(r["power"])
        self.assertTrue(r["map"]["path"])
        self.assertIsNone(r["chart"])

    def test_recent_rides_and_weekly_time(self):
        self.add("ZW1", seconds=2400, sport=2, sub_sport=58)
        self.add("OUT", seconds=1800, sport=2)
        self.add("RUN", seconds=600, sport=1)
        data = rides.recent(self.db, self.user, today=self.start.date())
        self.assertEqual(sorted(r["id"] for r in data["rides"]), ["OUT", "ZW1"])
        self.assertEqual((data["weeks"][0]["rides"], data["weeks"][0]["hours"]), (2, 1.2))
        self.assertTrue(data["rides"][0]["url"].startswith("/apps/trainer/ride/"))

    def test_runs_are_not_rides(self):
        self.add("RUN", seconds=600, sport=1)
        self.assertIsNone(rides.detail(self.db, self.user, "RUN"))
        self.assertIsNone(rides.series_for(self.db, self.user, "RUN"))

    def test_normalized_power(self):
        times = list(range(3600))
        self.assertEqual(rides.normalized_power(times, [200] * 3600), 200)
        np_ = rides.normalized_power(times, [100 if t % 600 < 300 else 300 for t in times])
        self.assertGreater(np_, 200)

    def test_zones(self):
        zones = rides.hr_zones(list(range(0, 600)), [110] * 300 + [175] * 300, 190)
        self.assertEqual([z["minutes"] for z in zones], [5, 0, 0, 0, 5])


if __name__ == "__main__":
    unittest.main()
