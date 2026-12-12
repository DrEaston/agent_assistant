"""Studio #146: stimulus-v1, on synthetic sessions only (no real data)."""

import unittest
import tempfile
from datetime import date
from pathlib import Path

from apps.trainer import analysis, connector, rides, speed, stimulus
from database import Database

CS, TOP = 4.5, 8.0                     # m/s: a synthetic runner's critical speed and best 5 seconds
RUN = {"critical_speed": CS, "top_speed": TOP, "max_hr": 190}
RIDE = {"critical_power": 250, "peak_power": 900, "max_hr": 185}


def series(blocks):
    """[(seconds, value)] -> (times, values), one sample a second."""
    times, values, t = [], [], 0
    for seconds, value in blocks:
        for _ in range(seconds):
            times.append(t)
            values.append(value)
            t += 1
    times.append(t)
    values.append(values[-1] if values else None)
    return times, values


class StimulusSessionTests(unittest.TestCase):
    def test_easy_run_is_aerobic_only(self):
        t, v = series([(3600, 0.75 * CS)])
        s = stimulus.session("run", t, speeds=v, anchors=RUN)
        self.assertEqual(s["basis"], "speed")
        self.assertAlmostEqual(s["aerobic_minutes"], 60, delta=0.1)
        self.assertEqual((s["threshold_minutes"], s["severe_minutes"], s["neuromuscular_seconds"]), (0, 0, 0))

    def test_threshold_session_counts_its_reps(self):
        t, v = series([(900, 0.75 * CS)] + [(600, 0.97 * CS), (120, 0.7 * CS)] * 3 + [(600, 0.75 * CS)])
        s = stimulus.session("run", t, speeds=v, anchors=RUN)
        self.assertAlmostEqual(s["threshold_minutes"], 30, delta=0.1)
        self.assertAlmostEqual(s["aerobic_minutes"], 31, delta=0.1)
        self.assertEqual(s["neuromuscular_seconds"], 0)

    def test_sprints_are_neuromuscular_not_threshold(self):
        t, v = series([(600, 0.75 * CS)] + [(10, 0.95 * TOP), (120, 0.3 * CS)] * 8)
        s = stimulus.session("run", t, speeds=v, anchors=RUN)
        self.assertEqual(s["neuromuscular_seconds"], 80)
        self.assertEqual(s["threshold_minutes"], 0)

    def test_mixed_session_keeps_each_dimension_apart(self):
        t, v = series([(1200, 0.75 * CS), (480, 0.95 * CS), (240, 1.15 * CS), (20, 0.95 * TOP), (300, 0.7 * CS)])
        s = stimulus.session("run", t, speeds=v, anchors=RUN)
        self.assertAlmostEqual(s["aerobic_minutes"], 25, delta=0.1)
        self.assertAlmostEqual(s["threshold_minutes"], 8, delta=0.1)
        self.assertAlmostEqual(s["severe_minutes"], 4, delta=0.1)
        self.assertEqual(s["neuromuscular_seconds"], 20)
        self.assertNotIn("load", s)   # no summed score
        self.assertNotIn("total", s)

    def test_ride_uses_power_and_its_own_calibration(self):
        t, v = series([(1800, 160), (600, 235), (15, 700)])
        s = stimulus.session("ride", t, watts=v, anchors=RIDE)
        self.assertEqual(s["basis"], "power")
        self.assertAlmostEqual(s["aerobic_minutes"], 30, delta=0.1)   # 0.64 x CP: aerobic for a ride
        self.assertAlmostEqual(s["threshold_minutes"], 10, delta=0.1)
        self.assertEqual(s["neuromuscular_seconds"], 15)   # 700 W is above 0.70 x peak power
        run_floor = stimulus.BANDS["run"]["floor"]
        self.assertLess(stimulus.BANDS["ride"]["floor"], run_floor)

    def test_heart_rate_only_leaves_neuromuscular_unknown(self):
        t, h = series([(1800, 140), (600, 165)])
        s = stimulus.session("ride", t, hrs=h, anchors=RIDE)
        self.assertEqual(s["basis"], "heart_rate")
        self.assertIsNone(s["neuromuscular_seconds"])
        self.assertIn("neuromuscular", s["missing"])
        self.assertAlmostEqual(s["aerobic_minutes"], 30, delta=0.1)
        self.assertAlmostEqual(s["threshold_minutes"], 10, delta=0.1)

    def test_no_data_is_none_not_zero(self):
        s = stimulus.session("run", [], anchors=RUN)
        self.assertEqual(s["missing"], list(stimulus.DIMENSIONS))
        self.assertIsNone(s["aerobic_minutes"])
        self.assertEqual(s["reason"], "no usable second-by-second intervals")
        s = stimulus.session("run", [0, 1, 2], speeds=[3.0, 3.0, 3.0], anchors={})
        self.assertIsNone(s["threshold_minutes"])
        self.assertEqual(s["reason"], "no anchor to measure against")

    def test_studio_174_no_usable_primary_intervals_are_missing(self):
        s = stimulus.session("run", [0, 1], speeds=[None, 3.5],
                             anchors={"critical_speed": CS, "top_speed": TOP})
        self.assertEqual(s["missing"], list(stimulus.DIMENSIONS))
        self.assertEqual(s["coverage_seconds"], 0)
        self.assertIsNone(s["aerobic_minutes"])

    def test_studio_174_complete_heart_rate_falls_back_from_unusable_primary(self):
        s = stimulus.session("run", [0, 1], speeds=[None, 3.5], hrs=[140, 140], anchors=RUN)
        self.assertEqual(s["basis"], "heart_rate")
        self.assertEqual(s["coverage_seconds"], 1)
        self.assertEqual(s["missing"], ["neuromuscular"])

    def test_studio_174_zero_power_is_measured_and_pause_differs_from_unknown(self):
        s = stimulus.session("ride", [0, 1, 2, 3], watts=[0, None, 0, 0], anchors=RIDE)
        self.assertEqual(s["basis"], "power")
        self.assertEqual(s["coverage_seconds"], 2)  # explicit zero is covered; None is unknown
        self.assertEqual(s["aerobic_minutes"], 0)
        self.assertEqual(s["missing"], [])

    def test_gaps_and_dropouts_count_as_nothing_done(self):
        t = [0, 1, 2, 600, 601]
        v = [3.5, 3.5, 3.5, 3.5, 3.5]
        s = stimulus.session("run", t, speeds=v, anchors=RUN)
        self.assertAlmostEqual(s["aerobic_minutes"] * 60, 12, delta=6)   # 1 + 1 + capped 10 seconds
        t2, v2 = series([(60, 3.5)])
        v2[10:20] = [None] * 10
        s2 = stimulus.session("run", t2, speeds=v2, anchors=RUN)
        self.assertAlmostEqual(s2["aerobic_minutes"] * 60, 50, delta=3)   # minutes keep one decimal

    def test_anchors_are_echoed_as_measured_inputs(self):
        anchors = dict(RUN, sources={"critical_speed": "speed.fit_critical_speed"})
        t, v = series([(60, 0.75 * CS)])
        s = stimulus.session("run", t, speeds=v, anchors=anchors)
        self.assertEqual(s["anchors"]["sources"]["critical_speed"], "speed.fit_critical_speed")
        self.assertTrue(s["estimated"])
        self.assertEqual(s["version"], "stimulus-v1")

    def test_existing_load_is_unchanged(self):
        row = {"moving_time_seconds": 3600, "average_heartrate": 150, "workout_category": "run"}
        self.assertAlmostEqual(analysis.load(row, 190), 60 * (150 / 190) * 0.64 * 2.718281828 ** (1.92 * 150 / 190),
                               places=6)


class StimulusHistoryTests(unittest.TestCase):
    def test_rolling_windows_keep_modalities_and_missing_apart(self):
        t, v = series([(1800, 0.75 * CS), (20, 0.95 * TOP)])
        run = stimulus.session("run", t, speeds=v, anchors=RUN)
        th, h = series([(3600, 140)])
        ride = stimulus.session("ride", th, hrs=h, anchors=RIDE)
        sessions = [dict(run, day="2026-12-10"), dict(run, day="2026-11-20"), dict(ride, day="2026-12-09")]
        out = stimulus.history(sessions, date(2026, 12, 12))
        week, six = out["windows"][7], out["windows"][42]
        self.assertEqual(week["run"]["sessions"], 1)
        self.assertEqual(six["run"]["sessions"], 2)
        self.assertEqual(six["run"]["neuromuscular_seconds"], 40)
        self.assertIsNone(week["ride"]["neuromuscular_seconds"])          # unknown, not zero
        self.assertEqual(week["ride"]["neuromuscular_unmeasured_sessions"], 1)
        self.assertEqual(week["ride"]["neuromuscular_covered_seconds"], 0)
        self.assertEqual(week["ride"]["aerobic_covered_seconds"], 3600)
        self.assertAlmostEqual(week["ride"]["aerobic_minutes"], 60, delta=0.1)
        self.assertNotIn("all", week)                                    # runs and rides never summed
        self.assertTrue(out["estimated"])

    def test_empty_history(self):
        out = stimulus.history([], "2026-12-12")
        self.assertEqual(out["windows"][7]["run"]["sessions"], 0)
        self.assertIsNone(out["windows"][42]["ride"]["aerobic_minutes"])


class StoredStimulusTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "stimulus.db"))
        self.db.init()
        self.user = self.db.create_user("stimulus@example.com", "Runner", "x", "admin")

    @staticmethod
    def streams(values, key):
        return {"time": {"data": list(range(len(values)))}, key: {"data": values},
                "distance": {"data": [i * 4 for i in range(len(values))]},
                "heartrate": {"data": [150] * len(values)}, "latlng": {"data": []}}

    def test_studio_146_reads_stored_runs_and_rides_without_combining_them(self):
        run_values = [3.4] * 600 + [7.0] * 10
        run_text = speed.pack(self.streams(run_values, "velocity_smooth"))
        conn = speed.ensure(self.db)
        conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, version, series, best5_mps, usual_mps) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (self.user, "run-1", "2026-12-10", speed.VERSION, run_text, 7.0, 3.4))

        watts = [250] * 1201 + [900] * 6
        ride_streams = self.streams(watts, "watts")
        ride_streams["velocity_smooth"] = {"data": [8.0] * len(watts)}
        ride_streams["cadence"] = {"data": [85] * len(watts)}
        rides.keep(self.db, self.user, "ride-1", "2026-12-09", ride_streams)

        result = stimulus.stored_history(self.db, self.user, today="2026-12-12", races={"5000": 1200})
        self.assertEqual([s["modality"] for s in result["sessions"]], ["ride", "run"])
        self.assertEqual(result["sessions"][0]["basis"], "power")
        self.assertEqual(result["sessions"][1]["basis"], "speed")
        week = result["history"]["windows"][7]
        self.assertEqual((week["run"]["sessions"], week["ride"]["sessions"]), (1, 1))
        self.assertNotIn("all", week)
        self.assertNotIn("total", result)

    def test_connector_tool_is_read_only_and_validates_date(self):
        tool = connector.tools().tools["trainer_stimulus"]
        self.assertTrue(tool.read_only)
        with self.assertRaises(Exception):
            connector.stimulus_history({"through": "not-a-date"})

    def test_studio_146_evaluation_keeps_dimensions_separate(self):
        rows = [
            {"aerobic_minutes": 10, "existing_load": 20},
            {"aerobic_minutes": 20, "existing_load": 30},
            {"aerobic_minutes": 30, "existing_load": 40},
        ]
        self.assertEqual(stimulus._association(rows, "aerobic_minutes", "existing_load"),
                         {"sessions": 3, "pearson_r": 1.0})
        short = stimulus._association(rows[:2], "aerobic_minutes", "existing_load")
        self.assertEqual(short, {"sessions": 2, "pearson_r": None})
        tool = connector.tools().tools["trainer_stimulus_evaluation"]
        self.assertTrue(tool.read_only)


if __name__ == "__main__":
    unittest.main()
