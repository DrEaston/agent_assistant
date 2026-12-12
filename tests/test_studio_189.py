"""Studio #189: Sprint / Intensity Load Score v1 outputs for stored watch runs (apps/trainer/sprint_load.py)."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.trainer import connector, legload, speed, sprint_load, strava
from database import Database
from tests.test_capstone import stream


def packed(segments):
    times, speeds, dists = stream(segments)
    return speed.pack({"time": {"data": times}, "velocity_smooth": {"data": speeds},
                       "distance": {"data": dists}, "latlng": {"data": []}})


EASY = [(1800, 2.8)]
STRIDES = [(600, 2.8)] + [(20, 5.3), (60, 2.2)] * 8 + [(300, 2.8)]
BESTS = {"1609": 330, "5000": 1140}   # a mile and a 5K: critical speed about 4.2 m/s
REPS = [(600, 2.8)] + [(90, 4.6), (90, 2.2)] * 6 + [(300, 2.8)]


class Studio189OutputTests(unittest.TestCase):
    """Each of the six fields, on synthetic streams."""

    def score(self, segments, easy=2.8, cs=4.0):
        return sprint_load.outputs(speed.unpack(packed(segments)), easy, cs)

    def test_studio_189_hard_efforts_come_from_the_frozen_detector(self):
        got = self.score(STRIDES)
        self.assertEqual(got["hard_efforts"], 8)
        self.assertEqual(len(got["efforts"]), 8)
        self.assertTrue(all(6 <= e["seconds"] <= 180 for e in got["efforts"]))
        self.assertEqual(self.score(EASY)["hard_efforts"], 0)

    def test_studio_189_sprint_count_only_counts_sprint_grade_efforts(self):
        self.assertEqual(self.score(STRIDES)["sprint_count"], 8)    # 5.3 m/s is 1.9 x easy
        reps = self.score(REPS)
        self.assertGreater(reps["hard_efforts"], 0)
        self.assertEqual(reps["sprint_count"], reps["hard_efforts"])   # 4.6 m/s is 1.6 x easy
        self.assertEqual(self.score(REPS, easy=4.0)["sprint_count"], 0)   # 1.15 x a faster easy speed

    def test_studio_189_peak_effort_is_the_longest_hard_effort(self):
        self.assertLess(abs(self.score(STRIDES)["peak_effort_seconds"] - 20), 4)
        self.assertGreater(self.score(REPS)["peak_effort_seconds"], 80)
        self.assertEqual(self.score(EASY)["peak_effort_seconds"], 0)

    def test_studio_189_anaerobic_load_is_running_above_critical_speed(self):
        reps = self.score(REPS)["anaerobic_load_m"]
        self.assertGreater(reps, 0)
        self.assertEqual(self.score(EASY)["anaerobic_load_m"], 0)
        self.assertGreater(reps, self.score(REPS, cs=4.4)["anaerobic_load_m"])
        none = self.score(REPS, cs=None)
        self.assertIsNone(none["anaerobic_load_m"])   # missing is not zero
        self.assertIn("critical_speed", none["missing"])

    def test_studio_189_leg_stress_is_legloads_leg_load(self):
        got = self.score(STRIDES)
        self.assertGreater(got["leg_stress"], self.score(EASY)["leg_stress"])
        self.assertEqual(got["leg_stress"], legload.score_run(packed(STRIDES), 2.8)["leg_load"])

    def test_studio_189_recovery_warning_needs_history_and_a_clear_jump(self):
        self.assertEqual(sprint_load.warning(100, None, [10, 12], []),
                         (False, "fewer than 3 earlier runs with hard efforts in the last 28 days"))
        warn, why = sprint_load.warning(100, None, [10, 12, 14], [])
        self.assertTrue(warn)
        self.assertIn("leg stress", why)
        self.assertEqual(sprint_load.warning(15, None, [10, 12, 14], []), (False, ""))
        warn, why = sprint_load.warning(15, 300, [10, 12, 14], [50, 60, 70])
        self.assertTrue(warn)
        self.assertIn("anaerobic", why)


class Studio189StoredTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "sprint.db"))
        self.db.init()
        self.user = self.db.create_user("sprint@example.com", "Runner", "x", "admin")
        strava.Sync(self.db)._conn()
        speed.ensure(self.db)

    def add(self, external_id, day, segments, source="coros", kind="Run", bests=None):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, "
                     "started_at_local) VALUES (?, ?, ?, ?, ?)", (source, external_id, self.user, kind, day + "T07:00:00"))
        conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, version, series, best5_mps, usual_mps, "
                     "bests_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (self.user, external_id, day, speed.VERSION, packed(segments), 5.3, 2.8,
                      json.dumps(BESTS if bests is None else bests)))
        conn.commit()

    def test_studio_189_every_watch_run_gets_a_row_and_strava_copies_are_left_out(self):
        for i in range(4):
            self.add(f"c{i}", f"2026-12-0{i + 1}", EASY if i % 2 else STRIDES)
        self.add("c-ride", "2026-12-05", EASY, kind="Ride")
        self.add("s1", "2026-12-05", STRIDES, source="strava")
        got = sprint_load.rebuild(self.db, self.user)
        self.assertEqual(got["runs"], 4)
        out = sprint_load.rows(self.db, self.user)
        self.assertEqual([r["external_id"] for r in out], ["c0", "c1", "c2", "c3"])
        for r in out:
            for field in sprint_load.FIELDS:
                self.assertIn(field, r)
            self.assertEqual(r["version"], sprint_load.VERSION)

    def test_studio_189_warning_flags_a_big_session_after_easy_weeks(self):
        for i in range(4):
            self.add(f"s{i}", f"2026-11-0{i + 1}", [(600, 2.8)] + [(20, 5.0), (60, 2.2)] * 2 + [(300, 2.8)])
        self.add("big", "2026-11-06", STRIDES + [(20, 5.3), (60, 2.2)] * 8)
        sprint_load.rebuild(self.db, self.user)
        out = {r["external_id"]: r for r in sprint_load.rows(self.db, self.user)}
        self.assertFalse(out["s0"]["recovery_warning"])
        self.assertTrue(out["big"]["recovery_warning"])
        self.assertIn("leg stress", out["big"]["warning_reason"])
        self.assertTrue(all(r["critical_speed"] for r in out.values()))
        self.assertTrue(all(r["anaerobic_load_m"] is not None for r in out.values()))

    def test_studio_189_rebuild_is_repeatable_and_strava_anchors_are_not_used(self):
        self.add("c1", "2026-12-01", STRIDES)
        first = sprint_load.rebuild(self.db, self.user)
        before = [dict(r, computed_at="") for r in sprint_load.rows(self.db, self.user)]
        # a Strava run with a much faster usual speed and best efforts changes nothing
        self.add("s1", "2026-12-01", [(1800, 4.5)], source="strava", bests={"1609": 300, "5000": 1000})
        sprint_load.rebuild(self.db, self.user)
        after = [dict(r, computed_at="") for r in sprint_load.rows(self.db, self.user)]
        self.assertEqual(before, after)
        self.assertEqual(first["runs"], 1)

    def test_studio_189_stale_after_a_new_run_and_tool_is_read_only(self):
        self.add("c1", "2026-12-01", STRIDES)
        self.assertTrue(sprint_load.stale(self.db, self.user))
        sprint_load.rebuild(self.db, self.user)
        self.assertFalse(sprint_load.stale(self.db, self.user))
        self.add("c2", "2026-12-02", EASY)
        self.assertTrue(sprint_load.stale(self.db, self.user))
        tool = connector.tools().tools["trainer_sprint_load"]
        self.assertTrue(tool.read_only)


if __name__ == "__main__":
    unittest.main()
