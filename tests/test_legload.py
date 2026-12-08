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

    def test_repeated_surges_count_the_longest_set(self):
        e = lambda at: {"at": at, "seconds": 20, "avg_mps": 5.0}
        out = legload.score([e(0), e(60), e(120), e(1000), e(1060)], 2.8)
        self.assertEqual(out["longest_set"], 3)
        self.assertEqual(legload.score([e(0), e(500)], 2.8)["longest_set"], 1)
        self.assertEqual(legload.score([], 2.8)["longest_set"], 0)

    def test_fast_seconds_counts_only_sprint_grade_efforts(self):
        efforts = [{"at": 0, "seconds": 10, "avg_mps": 5.0}, {"at": 100, "seconds": 30, "avg_mps": 3.6}]
        got = legload.score(efforts, 3.0)
        self.assertEqual(got["fast_seconds"], 10)
        self.assertEqual(legload.score(efforts, None)["fast_seconds"], 0)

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
        self.assertGreater(flat["peak_accel"], 0)

    def test_peak_accel_is_the_sharpest_push_off_into_an_effort(self):
        times = list(range(40))
        sharp = [3.0] * 10 + [3.0, 4.5, 6.0, 6.0] + [6.0] * 16 + [3.0] * 10   # +3 m/s in 2 s, at second 10
        gentle = [3.0] * 10 + [3.0 + 0.1 * i for i in range(20)] + [3.0] * 10
        effort = [{"at": 11, "seconds": 20, "avg_mps": 5.5}]
        self.assertEqual(legload.peak_accel(effort, times, sharp), 1.0)
        self.assertLess(legload.peak_accel(effort, times, gentle), legload.peak_accel(effort, times, sharp))
        self.assertEqual(legload.peak_accel([], times, sharp), 0.0)
        self.assertEqual(legload.peak_accel(effort, times, [None] * 40), 0.0)

    def test_peak_accel_ignores_speed_rises_outside_hard_efforts(self):
        times = list(range(100))
        speeds = [2.0, 2.0, 2.0, 6.0] + [3.0] * 96   # a jump at the start, no effort there
        self.assertEqual(legload.peak_accel([{"at": 50, "seconds": 20, "avg_mps": 3.0}], times, speeds), 0.0)

    def test_hr_response_reads_past_the_end_of_a_short_effort(self):
        times = list(range(80))
        hr = [140] * 20 + [141 + i for i in range(40)] + [180] * 20   # HR climbs through and after a 20 s effort
        effort = [{"at": 20, "seconds": 20, "avg_mps": 5.5}]
        got = legload.hr_response(effort, times, hr)
        self.assertEqual(got["hr_rise"], 40.0)   # 140 before, 180 at the peak
        self.assertEqual(got["hr_lag"], 50)   # peaked 30 s after it ended, not at its end
        self.assertGreater(got["hr_rise"], legload.hr_response(effort, times[:41], hr[:41])["hr_rise"])
        self.assertIsNone(legload.hr_response(effort, times, [None] * 80))
        self.assertIsNone(legload.hr_response([], times, hr))

    def test_real_run_with_heart_rate_gets_hr_response(self):
        times, speeds, dists = stream([(600, 2.8)] + [(20, 5.3), (60, 2.2)] * 4)
        s = {"t": times, "v": [round(v * 100) for v in speeds], "d": [round(d * 10) for d in dists],
             "hr": [140 + i // 20 for i in range(len(times))]}
        packed = base64.b64encode(zlib.compress(json.dumps(s).encode())).decode()
        got = legload.score_run(packed, 2.8)
        self.assertGreater(got["hr_rise"], 0)
        s.pop("hr")
        packed = base64.b64encode(zlib.compress(json.dumps(s).encode())).decode()
        self.assertNotIn("hr_rise", legload.score_run(packed, 2.8))




class WeekScoresTest(unittest.TestCase):
    def test_nothing_without_runs_or_easy_speed(self):
        self.assertEqual(legload.week_scores(None, 1, [], 2.8), {})
        self.assertEqual(legload.week_scores(None, 1, ["1"], None), {})

    def test_week_totals_from_saved_series(self):
        import tempfile, os
        from unittest import mock
        import database
        from apps.trainer import speed
        with tempfile.TemporaryDirectory() as d:
            db = database.Database(os.path.join(d, "t.db")) if hasattr(database, "Database") else None
            if db is None:
                self.skipTest("no Database class")
            speed.ensure(db)
            db.connect().execute("INSERT INTO tr_run_speed (user_id, external_id, day, series) VALUES (1, 'a', '2026-12-01', 'x')")
            db.connect().execute("INSERT INTO tr_run_speed (user_id, external_id, day, series) VALUES (1, 'b', '2026-12-02', 'y')")
            fake = {"a": {"hard_efforts": 2, "hard_seconds": 40, "peak_seconds": 20, "leg_load": 3.0},
                    "b": {"hard_efforts": 1, "hard_seconds": 10, "peak_seconds": 10, "leg_load": 1.5}}
            with mock.patch.object(legload, "score_run", side_effect=lambda packed, easy: fake[{"x": "a", "y": "b"}[packed]]):
                out = legload.week_scores(db, 1, ["a", "b"], 2.8)
            # Database.close intentionally keeps the app-wide connection alive. This test owns its temporary
            # instance, so release it before Windows removes the temporary directory.
            db.conn.close()
            db.conn = None
        self.assertEqual((out["leg_load"], out["hard_efforts"], out["hard_seconds"]), (4.5, 3, 50))


class RelativeEffortGapTests(unittest.TestCase):
    def test_flags_high_leg_load_with_easy_looking_relative_effort(self):
        runs = [{"id": "stride", "minutes": 30, "suffer_score": 15, "leg_load": 9.0},
                {"id": "easy1", "minutes": 30, "suffer_score": 30, "leg_load": 0},
                {"id": "easy2", "minutes": 30, "suffer_score": 36, "leg_load": 1.0},
                {"id": "tempo", "minutes": 30, "suffer_score": 90, "leg_load": 6.0}]
        out = legload.relative_effort_gap(runs)
        missed = {r["id"] for r in out["runs"] if r["missed"]}
        self.assertEqual(missed, {"stride"})
        self.assertEqual(out["runs"][0]["re_per_min"], 0.5)

    def test_needs_three_runs_with_relative_effort(self):
        self.assertEqual(legload.relative_effort_gap([{"id": "a", "minutes": 30, "suffer_score": 10, "leg_load": 2}]), {})
        self.assertEqual(legload.relative_effort_gap([{"id": "a", "minutes": 0, "suffer_score": 10}] * 5), {})


class WeekRelativeEffortTests(unittest.TestCase):
    def test_empty_without_leg_scores(self):
        self.assertEqual(legload.week_relative_effort(None, 1, {}), {})

    def test_reads_relative_effort_for_the_weeks_runs(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE trainer_imported_workouts (external_id TEXT, user_id INTEGER, suffer_score REAL, moving_time_seconds INTEGER)")
        data = [("stride", 15, 1800), ("easy1", 30, 1800), ("easy2", 36, 1800), ("tempo", 90, 1800)]
        conn.executemany("INSERT INTO trainer_imported_workouts VALUES (?, 1, ?, ?)", data)

        class Db:
            def connect(self):
                return conn
        leg = {"runs": {"stride": {"leg_load": 9.0}, "easy1": {"leg_load": 0}, "easy2": {"leg_load": 1.0}, "tempo": {"leg_load": 6.0}}}
        out = legload.week_relative_effort(Db(), 1, leg)
        self.assertEqual({r["id"] for r in out["runs"] if r["missed"]}, {"stride"})


if __name__ == "__main__":
    unittest.main()
