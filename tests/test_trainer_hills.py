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
from unittest.mock import patch

from fastapi import HTTPException

from apps.trainer import coach, routes, runpage, speed, strava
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


def short_repeats(gps=True, uphill_recovery=False, return_down=True, runout=0, exit_last=False):
    """Synthetic 5% out-and-backs with a delayed, sometimes incomplete descent."""
    v, a, ll, d = [], [], [], []
    distance = 0

    def sample(velocity, height, offset):
        nonlocal distance
        v.append(velocity)
        a.append(height)
        ll.append([offset / 111320, 0])
        d.append(distance)
        distance += velocity

    for i in range(720):
        sample(2.8, 0, (i - 720) * 2.8)
    for i, lag in enumerate((26, 11, 19, 30, 15, 24)):
        floor = 2 if gps and i and not uphill_recovery else 0
        for t in range(125):
            offset = 5.2 * t if t < 25 else 130 - (t - 25) * 1.3
            if runout and t >= 25:
                # Coast past the lap line, turn, then jog back to the start.
                offset = (130 + runout * (t - 25) / 8 if t < 33
                          else (130 + runout) * (125 - t) / 92)
            if exit_last and i == 5 and t >= 25:
                offset = 130 + (t - 25) * 1.5
            if uphill_recovery:
                offset = i * 260 + (130 + (t - 25) * 1.3 if t >= 25 else offset)
            rise = max(0, min(1, (t - (25 if uphill_recovery else lag)) / (lag if uphill_recovery else 25)))
            if return_down and not (exit_last and i == 5):
                rise = min(rise, (125 - t) / (100 - lag))
            base = i * 6.5 if not return_down else 0
            sample(5.2 if t < 25 else 1.3, base + max(floor, 6.5 * rise), offset)
    streams = {"time": {"data": list(range(len(v)))}, "velocity_smooth": {"data": v},
               "altitude": {"data": a}, "distance": {"data": d}}
    if gps:
        streams["latlng"] = {"data": ll}
    return streams


def no_altitude():
    return {k: s for k, s in hill_session().items() if k != "altitude"}


def old_pack(streams):
    """How a run was kept before version 14: no elevation key at all."""
    s = speed._unpack_series(speed.pack(streams))
    s.pop("a", None)
    return base64.b64encode(zlib.compress(json.dumps(s).encode())).decode()


def summary_of(streams):
    s = speed.summarize(speed.unpack(speed.pack(streams)), easy=2.8)
    return json.loads(s["hist_json"]), json.loads(s["efforts_json"])


class GradeTests(unittest.TestCase):
    def test_route_uses_local_uphill_effort_and_keeps_descents_at_ground_speed(self):
        series = {"t": list(range(61)), "v": [4] * 61, "d": [4 * i for i in range(61)],
                  "ll": [[0, i / 10000] for i in range(21)],
                  "a": [0.2 * min(i, 60 - i) for i in range(61)]}
        route = runpage.route_map(series, [], easy=3, cs=4, top=5)
        self.assertEqual([s["step"] for s in route["heat"]], [4])
        self.assertEqual(route["heat_gap"][0]["step"], runpage.heat_step(4 * 1.15, 3, 4, 5))
        self.assertEqual(route["heat_gap"][-1]["step"], 4)
        series["a"] = []
        self.assertEqual(runpage.route_map(series, [], easy=3, cs=4, top=5)["heat_gap"], [])

    def test_turn_past_lap_and_exit_after_final_repeat(self):
        hist, efforts = summary_of(short_repeats(runout=25, exit_last=True))
        self.assertEqual(len(efforts), 6)
        for e in efforts:
            self.assertAlmostEqual(e["grade"], 5, delta=0.3)
            self.assertTrue(speed.hill_view(e, MODEL)["flat_pace"])
        self.assertGreater(speed.run_load(hist, efforts, MODEL)[0], speed.d_prime_used(hist, MODEL["cs"]))

    def test_exit_needs_the_same_hill_and_a_matching_peak(self):
        for mismatch in ("route", "peak"):
            data = short_repeats(exit_last=True)
            if mismatch == "route":
                for point in data["latlng"]["data"][-125:]:
                    point[1] += 0.001
            else:
                heights = data["altitude"]["data"]
                heights[-125:] = [min(a, 4) for a in heights[-125:]]
            _, efforts = summary_of(data)
            self.assertTrue(speed.uphill(efforts[-2]))
            self.assertFalse(speed.uphill(efforts[-1]), mismatch)

    def test_distant_turn_after_uphill_recovery_does_not_count(self):
        _, efforts = summary_of(short_repeats(runout=55))
        self.assertFalse(any(speed.uphill(e) for e in efforts))

    def test_late_peaks_credit_only_the_sprints(self):
        for gps in (True, False):
            hist, efforts = summary_of(short_repeats(gps=gps))
            self.assertEqual(len(efforts), 6)
            for e in efforts:
                self.assertEqual(e["kind"], "stride")
                self.assertAlmostEqual(e["grade"], 5, delta=0.3)
                self.assertTrue(speed.hill_view(e, MODEL)["flat_pace"])
            self.assertGreater(speed.run_load(hist, efforts, MODEL)[0], speed.d_prime_used(hist, MODEL["cs"]))

    def test_uphill_recovery_is_not_a_hill_sprint(self):
        # With GPS even a later descent cannot turn an onward jog into a hill sprint.
        for gps, descent in ((False, False), (True, True)):
            hist, efforts = summary_of(short_repeats(gps=gps, uphill_recovery=True, return_down=descent))
            self.assertEqual(len(efforts), 6)
            self.assertFalse(any(speed.uphill(e) for e in efforts))
            self.assertEqual(speed.run_load(hist, efforts, MODEL)[0], speed.d_prime_used(hist, MODEL["cs"]))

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

    def render_run(self, view):
        return routes.render("trainer_run.html", title="Run", r=view, current=routes.BASE, page_url="x",
                             checkin_run=None, saved=None, shoe_list=[], feels=routes.shoes.FEELS,
                             run_session=None, race=None, race_here=False).body.decode()

    def test_explore_uses_corrected_rep_grade_and_cap_on_both_layers(self):
        self.add("late", "2026-11-20T15:00:00Z")
        data = short_repeats()
        speed._keep(self.db, self.user, "late", "2026-11-20", data, 2.8)
        model = dict(MODEL, cs=4.6, d_prime=200, vmax=7, flats=[(130, 5.65)])
        with patch.object(speed, "model_at", return_value=model), patch.object(speed, "easy_speed", return_value=2.8):
            page = runpage.explore(self.db, self.user, "late")
        rep, samples = page["efforts"][0], page["samples"]
        for name in ("a", "g", "vg", "v", "x", "hr"):
            self.assertEqual(len(samples[name]), len(samples["t"]))
        mid = samples["t"].index(rep["at"] + 12)
        self.assertTrue(rep["hill"]["capped"])
        self.assertEqual(samples["g"][mid], rep["grade"])
        self.assertAlmostEqual(samples["vg"][mid], 5.65, delta=0.05)
        self.assertGreater(samples["a"][mid], 2)  # the watch is still at the foot of the hill
        end = samples["t"].index(rep["at"] + rep["seconds"])
        self.assertEqual(samples["vg"][end+1:780], samples["v"][end+1:780])  # no extra credit on the jog
        route = page["map"]
        self.assertEqual(route["key"], runpage.heat_key(2.8, 4.6, 4.6 * runpage.HEAT_TOP))
        self.assertGreater(max(s["step"] for s in route["heat_gap"]), max(s["step"] for s in route["heat"]))
        html = self.render_run(page)
        for label in ('id="ex-terrain"', 'id="ex-gap"', 'data-pace="vg"', "flat eq.", "Capped at best flat pace"):
            self.assertIn(label, html)

    def test_out_and_back_ascent_and_watch_total_in_both_units(self):
        self.add("gain", "2026-11-20T15:00:00Z")
        speed._keep(self.db, self.user, "gain", "2026-11-20", hill_session(reps=2), 2.8)
        page = runpage.explore(self.db, self.user, "gain", pace_unit="km")
        self.assertAlmostEqual(page["net_grade_pct"], 0, delta=0.1)
        self.assertEqual(page["elevation_gain"], "+30 m")
        self.assertIn("Elevation gain</span><strong>+30 m", self.render_run(page))
        self.db.connect().execute("UPDATE trainer_imported_workouts SET elevation_gain_meters=95")
        self.assertEqual(runpage.detail(self.db, self.user, "gain")["elevation_gain"], "+312 ft")
        self.assertEqual(runpage.detail(self.db, self.user, "gain", pace_unit="km")["elevation_gain"], "+95 m")

    def test_no_terrain_or_toggle_for_treadmill_and_flat_noise(self):
        flat = short_repeats()
        flat["altitude"]["data"] = [40 + (i % 2) * 0.5 for i in flat["time"]["data"]]
        for name, data, gain in (("flat", flat, "+0 ft"), ("indoor", no_altitude(), None)):
            self.add(name, "2026-11-20T15:00:00Z")
            speed._keep(self.db, self.user, name, "2026-11-20", data, 2.8)
            page = runpage.explore(self.db, self.user, name)
            self.assertEqual(page["elevation_gain"], gain)
            self.assertFalse(page["adjustable"])
            html = self.render_run(page)
            self.assertNotIn('id="ex-terrain"', html)
            self.assertNotIn('data-pace="vg"', html)
            self.assertIn('id="ex-line"', html)

    def test_refresh_regrades_kept_series_without_fetching(self):
        for source in ("coros", "strava"):
            self.add(source, "2026-11-20T15:00:00Z")
            self.db.connect().execute("UPDATE trainer_imported_workouts SET source=? WHERE external_id=?",
                                      (source, source))
            data = short_repeats(runout=25, exit_last=True)
            speed._keep(self.db, self.user, source, "2026-11-20", data, 2.8)
        self.db.connect().execute("UPDATE tr_run_speed SET version=15, efforts_json='[]'")
        self.assertEqual(speed.refresh(self.db, self.user), 2)
        self.assertEqual(speed._waiting(self.db, self.user, 10), [])
        for source in ("coros", "strava"):
            view = runpage.detail(self.db, self.user, source)
            self.assertEqual(view["hill_reps"], 6)
            self.assertTrue(all(e["hill"]["flat_pace"] for e in view["efforts"]))

    def test_manual_grade_without_altitude_survives_resummary_and_can_be_cleared(self):
        data = short_repeats()
        del data["altitude"]
        # A different watch lap in the middle splits these strides into separate groups.
        data["laps"] = [{"start": 970, "seconds": 40, "metres": 200}]
        self.add("group", "2026-11-20T15:00:00Z")
        speed._keep(self.db, self.user, "group", "2026-11-20", data, 2.8)
        page = lambda: runpage.detail(self.db, self.user, "group")
        key = page()["grade_groups"][0]["key"]
        self.assertFalse(speed.set_group_grade(self.db, self.user + 1, "group", key, 5))
        self.assertFalse(speed.set_group_grade(self.db, self.user, "group", "unknown", 5))
        with patch.dict(routes._state, db=self.db), patch.object(routes, "get_current_user_id", return_value=self.user):
            for bad in ("nan", "inf", "-101", "bad"):
                with self.assertRaises(HTTPException):
                    routes.run_grade("group", key, bad, "")
            token = routes._viewing.set(self.user)
            try:
                with self.assertRaises(HTTPException):
                    routes.run_grade("group", key, "5", "")
            finally:
                routes._viewing.reset(token)
            self.assertEqual(routes.run_grade("group", key, "5", "").status_code, 303)
            self.db.connect().execute("UPDATE tr_run_speed SET version=14")
            view = page()  # opening before the background refresh also preserves the override
            self.assertEqual(view["hill_reps"], 2)
            self.assertTrue(all(e["grade"] == 5 and e["hist"] for e in view["efforts"][:2]))
            self.assertTrue(all("grade" not in e for e in view["efforts"][2:]))
            self.assertGreater(speed.hill_points(view["efforts"], MODEL["cs"]), 0)
            html = routes.render("trainer_run.html", title="Run", r=view, current=routes.BASE, page_url="x",
                                 checkin_run=None, saved=None, shoe_list=[], feels=routes.shoes.FEELS,
                                 run_session=None, race=None, race_here=False).body.decode()
            self.assertIn("Use detected grade", html)
            self.assertIn("no elevation", html)
            self.assertIn("scored as", html)
            routes.run_grade("group", key, "", "1")
            self.assertTrue(all("hist" not in e and "grade" not in e for e in page()["efforts"]))

    def test_zero_override_removes_credit_and_shows_original_detection(self):
        self.add("hill", "2026-11-20T15:00:00Z")
        speed._keep(self.db, self.user, "hill", "2026-11-20", short_repeats(), 2.8)
        key = runpage.detail(self.db, self.user, "hill")["grade_groups"][0]["key"]
        self.assertTrue(speed.set_group_grade(self.db, self.user, "hill", key, 0))
        view = runpage.explore(self.db, self.user, "hill")
        self.assertEqual(view["hill_reps"], 0)
        self.assertEqual(view["samples"]["g"][732], 0)
        self.assertEqual(view["samples"]["vg"][732], view["samples"]["v"][732])
        self.assertTrue(all(e["detected_grade"] >= 4.5 and "hist" not in e for e in view["efforts"]))
        self.assertTrue(speed.set_group_grade(self.db, self.user, "hill", key, None))
        self.assertEqual(runpage.detail(self.db, self.user, "hill")["hill_reps"], 6)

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
