"""Hill credit (speed.py, hills). Strava run 12682212748 (Oct 17, 2024): 10 x 300 m hill sprints up a steady ~5% in
Tempe, reps 53-67 s. Scored on pace alone it was 214 speed points and looked easier than it was; at flat-equivalent
pace (x1.16 at 5%) about double, with no near-sprint metres (uphill reps count at their real ground speed)."""

import base64
import json
import tempfile
import unittest
import zlib
from datetime import date
from pathlib import Path

from apps.trainer import coach, speed, strava
from database import Database

REP_SPEED, REP_SECONDS = 4.92, 61       # 300 m in 61 s: 5:27/mi
MODEL = {"cs": 4.0, "vmax": 6.0, "flats": []}   # threshold 6:42/mi; near-sprint from 5.4 m/s (90% of 6.0)


def hill_session(grade=5.0, reps=10):
    """Strava-style streams: a 10-minute flat jog, then `reps` x 300 m up a steady `grade`% hill at 4.92 m/s, each
    with a slow jog back down to the bottom. grade=0 is the same session on the flat; a negative grade runs the reps
    downhill."""
    t, v, d, a = [], [], [], []
    dist, alt = 0.0, 350.0

    def go(speed_mps, slope):
        nonlocal dist, alt
        t.append(len(t))
        v.append(speed_mps)
        d.append(round(dist, 1))
        a.append(round(alt, 2))
        dist += speed_mps
        alt += speed_mps * slope / 100

    for _ in range(600):
        go(2.7, 0)
    for _ in range(reps):
        for _ in range(REP_SECONDS):
            go(REP_SPEED, grade)
        back = REP_SPEED * REP_SECONDS / 1.6   # seconds to jog the 300 m back
        for _ in range(round(back)):
            go(1.6, -grade)
    return {"time": {"data": t}, "velocity_smooth": {"data": v}, "distance": {"data": d},
            "altitude": {"data": a}}


def no_altitude():
    return {k: s for k, s in hill_session().items() if k != "altitude"}


def old_pack(streams):
    """How a run was kept before version 14: no elevation key at all."""
    s = json.loads(zlib.decompress(base64.b64decode(speed.pack(streams))))
    s.pop("a", None)
    return base64.b64encode(zlib.compress(json.dumps(s).encode())).decode()


def summary_of(streams):
    s = speed.summarize(speed.unpack(speed.pack(streams)), easy=2.8)
    return json.loads(s["hist_json"]), json.loads(s["efforts_json"])


class GradeTests(unittest.TestCase):
    def test_elevation_is_kept(self):
        series = speed.unpack(speed.pack(hill_session()))
        self.assertTrue(series["alt_read"])
        self.assertEqual(series["a"][0], 350.0)
        # a run with no elevation (a treadmill) still counts as read with it: it isn't asked for again
        self.assertTrue(speed.unpack(speed.pack(no_altitude()))["alt_read"])
        self.assertFalse(speed.unpack(old_pack(no_altitude()))["alt_read"])

    def test_each_rep_gets_its_grade(self):
        _, efforts = summary_of(hill_session())
        reps = [e for e in efforts if e["kind"] == "300"]
        self.assertEqual(len(reps), 10)
        for e in reps:
            self.assertGreaterEqual(e["grade"], 4.5)
            self.assertLessEqual(e["grade"], 5.1)
            self.assertTrue(e["hist"])

    def test_flat_reps_have_no_hill_histogram(self):
        _, efforts = summary_of(hill_session(grade=0))
        self.assertTrue(all(abs(e["grade"]) < 1 and "hist" not in e for e in efforts))


class ScoringTests(unittest.TestCase):
    def test_uphill_reps_score_about_double_with_no_near_sprint(self):
        hist, efforts = summary_of(hill_session())
        as_run = speed.d_prime_used(hist, MODEL["cs"])
        points, near = speed.run_load(hist, efforts, MODEL)
        self.assertGreater(points / as_run, 1.6)
        self.assertLess(points / as_run, 2.2)
        # flat-equivalent speed (5.6 m/s) is past the near-sprint line, but the ground speed (4.92) isn't
        self.assertEqual(near, 0)

    def test_flat_runs_are_unchanged(self):
        hist, efforts = summary_of(hill_session(grade=0))
        points, near = speed.run_load(hist, efforts, MODEL)
        self.assertEqual(points, speed.d_prime_used(hist, MODEL["cs"]))
        self.assertEqual(near, speed.near_top_metres(hist, MODEL["vmax"]))

    def test_run_page_shows_flat_equivalent_pace(self):
        _, efforts = summary_of(hill_session())
        view = speed.hill_view(next(e for e in efforts if e["kind"] == "300"), MODEL)
        minutes, seconds = view["flat_pace"].split(":")
        self.assertTrue(4 * 60 + 5 <= int(minutes) * 60 + int(seconds) <= 5 * 60 + 10, view)
        self.assertFalse(view["capped"])

    def test_capped_at_his_best_flat_pace_for_that_length(self):
        hist, efforts = summary_of(hill_session())
        model = dict(MODEL, flats=[(300, 5.2), (100, 7.0)])   # his best flat ~300 m: 5.2 m/s; a stride doesn't count
        rep = next(e for e in efforts if e["kind"] == "300")
        self.assertAlmostEqual(speed.flat_factor(rep, model["flats"]), 5.2 / rep["avg_mps"], places=3)
        self.assertTrue(speed.hill_view(rep, model)["capped"])
        capped, _ = speed.run_load(hist, efforts, model)
        free, _ = speed.run_load(hist, efforts, MODEL)
        self.assertLess(capped, free)
        self.assertGreater(capped, speed.d_prime_used(hist, MODEL["cs"]))

    def test_no_flat_rep_that_long_caps_at_top_speed(self):
        rep = {"metres": 300, "avg_mps": 5.5, "grade": 10.0}
        self.assertAlmostEqual(speed.flat_factor(rep, [], vmax=6.0), 6.0 / 5.5)

    def test_downhill_counts_extra_near_sprint_and_no_extra_points(self):
        hist, efforts = summary_of(hill_session(grade=-5.0))
        model = dict(MODEL, vmax=5.2)   # near-sprint from 4.68 m/s: the reps are past it
        points, near = speed.run_load(hist, efforts, model)
        plain = speed.near_top_metres(hist, model["vmax"])
        self.assertEqual(points, speed.d_prime_used(hist, model["cs"]))
        self.assertGreater(plain, 2900)
        self.assertAlmostEqual(near / plain, 1.15, delta=0.01)


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.user = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        strava.Sync(self.db)._conn()   # the log's extra columns (started_at_local, ...)

    def add(self, external_id, started_at):
        self.db.add_trainer_imported_workout(external_id=external_id, activity_type="Run", workout_category="run",
                                             title="Hill sprints", started_at=started_at, user_id=self.user)

    def test_runs_years_back_are_read(self):
        self.add("12682212748", "2024-10-17T13:00:00Z")
        self.assertEqual([r["external_id"] for r in speed._waiting(self.db, self.user, 10, today=date(2026, 12, 2))],
                         ["12682212748"])

    def test_runs_kept_without_elevation_are_read_again(self):
        self.add("1", "2026-11-20T15:00:00Z")
        speed._store(self.db, self.user, "1", "2026-11-20", old_pack(no_altitude()), 2.8)   # kept before v14
        self.assertEqual([r["external_id"] for r in speed._waiting(self.db, self.user, 10)], ["1"])
        speed._keep(self.db, self.user, "1", "2026-11-20", hill_session(), easy=2.8)
        self.assertEqual(speed._waiting(self.db, self.user, 10), [])

    def test_an_old_run_is_read_when_asked_for(self):
        self.add("12682212748", "2014-10-17T13:00:00Z")
        self.assertEqual(speed._waiting(self.db, self.user, 10), [])   # older than LOOKBACK_WEEKS: fill() never reads it
        asked = []

        class Sync:
            db = self.db

            def _token(self, user_id):
                return "token"

            def call(self, url, token=""):
                asked.append(url)
                return hill_session()

        self.assertTrue(speed.read_now(Sync(), self.user, "12682212748"))
        self.assertIn("altitude", asked[0])
        self.assertFalse(speed.read_now(Sync(), self.user, "12682212748"))   # once
        self.assertEqual(len(asked), 1)


class SetLimitTests(unittest.TestCase):
    def sets(self, n):
        return [{"reps": 1, "metres": 300, "intensity": "feel", "seconds": 55 + i} for i in range(n)]

    def test_ten_reps_each_with_its_own_time_are_all_scored(self):
        self.assertEqual(len(coach.clean_sets(self.sets(10), limit=coach.TOOL_MAX_SETS)), 10)

    def test_too_many_sets_are_refused_not_dropped(self):
        with self.assertRaises(coach.Invalid):
            coach.clean_sets(self.sets(7))
        with self.assertRaises(coach.Invalid):
            coach.clean_sets(self.sets(21), limit=coach.TOOL_MAX_SETS)


if __name__ == "__main__":
    unittest.main()
