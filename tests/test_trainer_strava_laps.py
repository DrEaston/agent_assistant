"""Strava runs use his watch laps for reps too (speed.strava_laps), as COROS runs do. Nov 29, 2026: his 200s on Nov 28
(Strava copy) read 33, 32, 32, 34, 33 s from the speed data; his watch laps said 34, 35, 34, 34, 33."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.trainer import speed
from database import Database

LAPS = [(34, 213.3), (35, 216.3), (34, 212.4), (34, 211.3), (33, 208.9)]


def track_session():
    """Strava-style streams: jog, then five 200s (fast through the middle, a slower first and last few seconds,
    as a rep really is) with 95 s jogs; and the matching Strava laps (start_index into the streams)."""
    t, v, d, laps = [], [], [], [{"start_index": 0, "elapsed_time": 300, "distance": 800.0}]
    dist = 0.0

    def go(speed_mps):
        nonlocal dist
        t.append(len(t))
        v.append(speed_mps)
        d.append(round(dist, 1))
        dist += speed_mps

    for _ in range(300):
        go(2.7)
    for seconds, metres in LAPS:
        laps.append({"start_index": len(t), "elapsed_time": seconds, "distance": metres})
        top = (metres - 2 * 3 * 4.5) / (seconds - 6)
        for s in range(seconds):
            go(4.5 if s < 3 or s >= seconds - 3 else top)
        laps.append({"start_index": len(t), "elapsed_time": 95, "distance": 140.0})
        for _ in range(95):
            go(1.5)
    streams = {"time": {"data": t}, "velocity_smooth": {"data": v}, "distance": {"data": d}}
    return streams, laps


class StravaLapsTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "t.db"))
        self.db.init()
        self.user = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        self.streams, self.laps = track_session()

    def reps(self, laps):
        self.db.add_trainer_imported_workout(external_id="21156284815", activity_type="Run", workout_category="run",
                                             title="Morning Run", started_at="2026-11-28T15:10:00Z",
                                             user_id=self.user, laps=laps)
        row = speed._keep(self.db, self.user, "21156284815", "2026-11-28", self.streams, easy=2.8)
        return [(e["seconds"], e["metres"]) for e in row["efforts"] if e["kind"] == "200"]

    def test_watch_laps_give_the_rep_times(self):
        self.assertEqual(self.reps(self.laps), [(34, 213), (35, 216), (34, 212), (34, 211), (33, 209)])

    def test_without_laps_the_speed_data_decides(self):
        found = self.reps([])
        self.assertEqual(len(found), 5)
        self.assertTrue(all(s < w for (s, _), (w, _) in zip(found, LAPS)))   # trimmed: short of the watch's times

    def test_laps_arriving_later_rework_the_run(self):
        self.reps([])
        from apps.trainer import strava
        sync = strava.Sync(self.db)
        sync._conn()
        self.db.connect().execute("UPDATE trainer_imported_workouts SET laps_json = ? WHERE external_id = ?",
                                  (json.dumps(self.laps), "21156284815"))
        sync._laps_arrived(self.user, "21156284815")
        self.assertEqual(speed.refresh(self.db, self.user), 1)
        efforts = json.loads(self.db.connect().execute("SELECT efforts_json FROM tr_run_speed").fetchone()[0])
        self.assertEqual([e["seconds"] for e in efforts if e["kind"] == "200"], [34, 35, 34, 34, 33])


class AutoLapTests(unittest.TestCase):
    """Nov 4, 2026, 4 x 1600 on the track: the watch auto-lapped at 1 mile, then he pressed lap at the real finish."""

    LAPS = [{"start": 0, "seconds": 555, "metres": 1609.34}, {"start": 555, "seconds": 479, "metres": 1449.8},
            {"start": 1034, "seconds": 354, "metres": 1609.34}, {"start": 1388, "seconds": 7, "metres": 27.5},
            {"start": 1395, "seconds": 59, "metres": 43.0},
            {"start": 1454, "seconds": 354, "metres": 1609.34}, {"start": 1808, "seconds": 5, "metres": 20.3},
            {"start": 1813, "seconds": 59, "metres": 68.3}]

    def test_the_pressed_lap_finishes_the_rep(self):
        joined = speed.join_auto_laps(self.LAPS)
        self.assertEqual([round(l["seconds"]) for l in joined], [555, 479, 361, 59, 359, 59])
        self.assertAlmostEqual(joined[2]["metres"], 1636.84)

    def test_laps_he_pressed_himself_are_left_alone(self):
        pressed = [{"start": 0, "seconds": 34, "metres": 213.3}, {"start": 34, "seconds": 5, "metres": 10.0}]
        self.assertEqual(speed.join_auto_laps(pressed), pressed)

    def test_an_auto_lap_followed_by_a_real_lap_stays(self):
        easy = [{"start": 0, "seconds": 555, "metres": 1609.34}, {"start": 555, "seconds": 553, "metres": 1609.34}]
        self.assertEqual(speed.join_auto_laps(easy), easy)


if __name__ == "__main__":
    unittest.main()
