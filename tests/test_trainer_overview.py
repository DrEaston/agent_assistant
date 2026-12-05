"""Trainer's Overview (apps/trainer/analysis.py): weekly miles, fitness/fatigue/form, speed, and the week explained."""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from apps.trainer import analysis, plan, strava
from database import Database, reset_current_user_id, set_current_user_id

TODAY = date(2026, 11, 25)  # a Wednesday


def run(n, day, miles=6.0, minutes=48, hr=145.0, max_speed=6.0, name="Run"):
    return {"id": n, "type": "Run", "sport_type": "Run", "name": name, "start_date": f"{day}T13:00:00Z",
            "start_date_local": f"{day}T06:00:00Z", "distance": miles * strava.METERS_PER_MILE,
            "moving_time": minutes * 60, "average_heartrate": hr, "max_heartrate": 180.0, "max_speed": max_speed,
            "average_speed": miles * strava.METERS_PER_MILE / (minutes * 60)}


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "o.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "member")
        self.token = set_current_user_id(self.user)
        self.sync = strava.Sync(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_weekly_miles_fitness_and_speed(self):
        n = 0
        for back in range(0, 140):
            day = TODAY - timedelta(days=back)
            if day.weekday() == 4:
                continue  # Fridays off
            n += 1
            faster = day >= plan.week_start(TODAY) - timedelta(weeks=3)  # the last 4 weeks: quicker, more efficient
            self.sync._store(self.user, run(n, day, max_speed=7.0 if faster else 6.0,
                                            hr=140.0 if faster else 150.0), None)
        o = analysis.overview(self.db, self.user, miles_target=40, today=TODAY)
        self.assertEqual(len(o["miles"]), 16)
        self.assertEqual(o["miles"][-2]["miles"], 36.0)  # last full week: 6 runs of 6 mi
        self.assertTrue(o["miles"][-1]["current"])
        self.assertGreater(o["fitness"]["fitness"], 0)
        self.assertIn(o["fitness"]["form_label"], ("fresh", "balanced", "building (tired)", "very fatigued"))
        self.assertTrue(o["speed"]["faster"])
        self.assertTrue(o["speed"]["efficiency_up"])
        self.assertEqual(o["speed"]["top_pace_recent"], "3:50")  # 7 m/s

    def test_combined_counts_every_workout(self):
        monday = plan.week_start(TODAY)
        self.sync._store(self.user, run(1, monday, miles=5.0, minutes=40), None)
        ride = run(2, monday + timedelta(days=1), miles=22.0, minutes=80)
        ride.update(type="VirtualRide", sport_type="VirtualRide", name="Zwift")
        self.sync._store(self.user, ride, None)
        lift = run(3, monday + timedelta(days=1), miles=0.0, minutes=30)
        lift.update(type="WeightTraining", sport_type="WeightTraining", name="Weights")
        self.sync._store(self.user, lift, None)
        e = analysis.all_workouts(self.db, self.user, today=TODAY)
        now = e["weeks"][-1]
        self.assertTrue(now["current"])
        self.assertEqual((now["count"], now["hours"], now["run_miles"], now["ride_miles"]), (3, 2.5, 5.0, 22.0))
        self.assertEqual([w["kind"] for w in e["this_week"]][-1], "run")   # newest first; the run was Monday
        self.assertEqual(e["this_week"][-1]["url"], "/apps/trainer/run/1")

    def test_ride_types_match_the_rides_page(self):
        from apps.trainer import rides
        self.assertEqual(analysis.RIDE_TYPES, rides.RIDE_TYPES)

    def test_load_with_and_without_heart_rate(self):
        hard = analysis.load({"moving_time_seconds": 3600, "average_heartrate": 170}, 190)
        easy = analysis.load({"moving_time_seconds": 3600, "average_heartrate": 130}, 190)
        self.assertGreater(hard, easy)
        self.assertGreater(analysis.load({"moving_time_seconds": 3600, "workout_category": "run_threshold"}, 190),
                           analysis.load({"moving_time_seconds": 3600, "workout_category": "pilates"}, 190))

    def test_the_week_explained(self):
        store = plan.PlanStore(self.db)
        start = plan.week_start(TODAY)
        store.fill_week(start)
        self.sync._store(self.user, run(1, start + timedelta(days=1), miles=8.0), None)  # Tuesday
        lines = analysis.week_guidance(store.week_view(start, today=TODAY), today=TODAY)
        self.assertTrue(lines[0].startswith("8.0 of 40 miles so far"))
        self.assertTrue(any("Tuesday's hard workout isn't checked off (Strava has a run that day)" in l for l in lines))
        self.assertTrue(any(l.startswith("Strides 0 of 2") for l in lines))


class PredictionTests(unittest.TestCase):
    def test_predictions_use_threshold_and_head_start(self):
        from apps.trainer import analysis
        p = {x["name"]: x["time"] for x in analysis.predictions(4.5, 200)}
        self.assertEqual(p["5K"], analysis.speed.clock((5000 - 200) / 4.5))      # (distance - head start) / threshold speed
        self.assertEqual(list(p), ["800 m", "Mile", "3K", "5K", "10K"])
        self.assertEqual(analysis.predictions(None, 200), [])


class SpeedFigureTests(unittest.TestCase):
    def test_one_scale_for_load_fitness_limit_and_advantage(self):
        g = analysis.speed_figure(310, 280, 420, 150)
        self.assertEqual(g["limit"], round(420 / (420 * 1.08) * 300, 1))
        self.assertLess(g["advantage"], g["fitness"])
        self.assertLess(g["fitness"], g["load"])
        self.assertIsNone(analysis.speed_figure(None, None, None, None))
        self.assertIsNone(analysis.speed_figure(120, None, None, None)["fitness"])


class LoadStatusTests(unittest.TestCase):
    def test_this_weeks_load_against_speed_fitness(self):
        from apps.trainer import speed
        self.assertEqual(speed.load_status(100, 200, False), "easing off")
        self.assertEqual(speed.load_status(220, 200, False), "holding")
        self.assertEqual(speed.load_status(290, 200, False), "building")
        self.assertEqual(speed.load_status(500, 200, True), "over the limit")
        self.assertEqual(speed.load_status(50, 0, False), "starting")


class ClockTests(unittest.TestCase):
    def test_trainer_today_is_in_his_time_zone(self):
        import os
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from unittest import mock
        from apps.trainer import clock
        with mock.patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            self.assertEqual(clock.today(), datetime.now(ZoneInfo("America/Phoenix")).date())
        with mock.patch.dict(os.environ, {"APP_TIMEZONE": ""}):
            self.assertEqual(clock.today(), datetime.now(ZoneInfo("UTC")).date())


class TypicalAdvantageTests(unittest.TestCase):
    def test_a_long_effort_alone_gives_the_typical_advantage(self):
        from apps.trainer import speed
        cs, dp, how = speed.estimate([{"m": 4506, "t": 960, "day": date.today(), "src": "run"}])
        self.assertEqual(dp, speed.TYPICAL_D_PRIME)
        self.assertNotIn(" and ", how)


if __name__ == "__main__":
    unittest.main()


class SpeedTankTests(unittest.TestCase):
    """This week's speed points as a fuel gauge: what's left under the safe limit, and what lined-up workouts use."""

    def test_left_planned_and_over(self):
        from unittest import mock
        from apps.trainer import routes

        class Coach:
            def __init__(self, workouts):
                self.workouts = workouts

            def for_me(self):
                return [dict(w) for w in self.workouts]

        today = routes.clock.today().isoformat()
        lined_up = [{"id": 1, "day": today, "title": "300s and 1200s", "status": "sent", "sets": [], "rounds": 1}]
        fit = {"load": 546, "near": 0, "week": None}
        with mock.patch.object(routes, "_fit", side_effect=lambda ws, m: [w.update(fit=fit) for w in ws] or ws):
            tank = routes._speed_tank({"work_line": 834, "speed_work": 0}, Coach(lined_up), {})
            self.assertEqual((tank["left"], tank["planned"], tank["after_planned"], tank["over_by"]),
                             (834, 546, 288, 0))
            self.assertEqual(tank["planned_names"], ["300s and 1200s"])
            over = routes._speed_tank({"work_line": 834, "speed_work": 954}, Coach([]), {})
            self.assertEqual((over["left"], over["over_by"]), (0, 120))
            self.assertIsNone(routes._speed_tank({"work_line": None, "speed_work": 10}, Coach([]), {}))
