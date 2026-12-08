"""Capstone results rebuild (apps/trainer/capstone_report.py)."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.trainer import capstone_report as report, speed
from database import Database
from tests.test_capstone import stream


def run(day, kind, reps, found, suffer, minutes=45, rep_metres=None):
    leg = {"hard_efforts": found, "leg_load": found * 10.0} if found is not None else None
    return {"day": day, "type": kind, "reps": reps, "rep_metres": rep_metres, "minutes": minutes, "suffer": suffer,
            "series": None, "leg": leg}


class ReportTests(unittest.TestCase):
    def test_h1_counts_matches_and_splits_exploratory_from_forward(self):
        runs = [run("2026-11-01", "strides", 6, 6, 20), run("2026-12-03", "strides", 8, 6, 20),
                run("2026-12-04", "easy", None, 0, 20), run("2026-12-05", "track_reps", 4, None, 20)]
        self.assertEqual(report.h1(runs)["recall"], round(12 / 14, 3))
        late = report.h1(runs, report.FORWARD_FROM)
        self.assertEqual((late["runs"], late["stated"], late["detected"]), (1, 8, 6))
        self.assertEqual((late["recall"], late["precision"], late["met"]), (0.75, 1.0, False))
        self.assertIsNone(report.h1([], report.FORWARD_FROM)["met"])

    def test_h2_compares_relative_effort_per_minute_and_needs_enough_runs(self):
        short = [run("2026-11-0%d" % i, "strides", 6, 6, 10 + i) for i in range(1, 6)]
        easy = [run("2026-10-0%d" % i, "easy", None, 0, 40 + i) for i in range(1, 6)]
        got = report.h2(short + easy)
        self.assertLess(got["difference"], 0)
        self.assertEqual(got, report.h2(short + easy))                       # same data, same interval
        self.assertTrue(got["underrated"])
        self.assertIn("note", report.h2(short[:2] + easy))

    def test_track_session_is_found_and_flagged_against_earlier_runs(self):
        earlier = [run("2026-11-%02d" % d, "strides", 6, 3, 20) for d in range(1, 6)]
        track = run(report.TRACK_DAY, "track_reps", 18, 18, 60, rep_metres=400)
        got = report.track_check(earlier + [track])
        self.assertEqual((got["efforts_found"], got["high"]), (18, True))
        self.assertEqual(report.track_check(earlier), {"found": False})

    def test_rebuild_from_stored_runs_writes_only_summaries(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = Database(str(Path(tmp) / "r.db"))
            db.init()
            user = db.create_user("r@example.com", "R", "x", "member")
            conn = db.connect()
            speed.ensure(db)
            t, v, d = stream([(50 * 60, 2.8)] + [(20, 5.3), (60, 2.2)] * 6)
            packed = speed.pack({"time": {"data": t}, "velocity_smooth": {"data": v}, "distance": {"data": d}})
            conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, "
                         "workout_category, title, started_at, moving_time_seconds, suffer_score) VALUES "
                         "('strava', '1', ?, 'Run', 'run', '6x strides', '2026-12-03T07:00:00', 3000, 30)", (user,))
            conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, series, usual_mps) "
                         "VALUES (?, '1', '2026-12-03', ?, 2.8)", (user, packed))
            for i in range(5):
                conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, usual_mps) VALUES (?, ?, '2026-11-0'||?, 2.8)",
                             (user, f"x{i}", i + 1))
            conn.commit()
            result = report.build(db, user, today=__import__("datetime").date(2026, 12, 8))
            self.assertEqual(result["h1_confirmatory"]["detected"], 6)
            self.assertEqual(result["h1_confirmatory"]["recall"], 1.0)
            out = Path(tmp) / "out"
            report.write(result, out)
            text = (out / "results.json").read_text()
            self.assertNotIn('"1"', text)
            self.assertEqual(json.loads(text)["labels"], {"strides": 1})
            self.assertTrue((out / "labels.svg").exists())
            db.conn.close()


if __name__ == "__main__":
    unittest.main()
