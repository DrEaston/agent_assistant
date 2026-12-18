"""Regression coverage for Studio #242's threshold increase after a worse race."""

import unittest
import sqlite3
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

    def test_studio_242_dashboard_ignores_replaced_provider_speed_copy(self):
        class Database:
            def __init__(self):
                self.conn = sqlite3.connect(":memory:")
                self.conn.row_factory = sqlite3.Row

            def connect(self):
                return self.conn

        db = Database()
        speed.ensure(db)
        db.conn.execute(
            """CREATE TABLE trainer_imported_workouts (
                   id INTEGER PRIMARY KEY, user_id INTEGER, external_id TEXT, source TEXT,
                   strava_deleted_at TEXT DEFAULT '')""")
        # These are two provider records for the same Dec 12 race. The Strava import remains as provenance after
        # COROS replaces it, but its derived speed row must not count as another activity in the dashboard model.
        db.conn.executemany(
            "INSERT INTO trainer_imported_workouts (user_id, external_id, source, strava_deleted_at) VALUES (?, ?, ?, ?)",
            [(1, "coros-race", "coros", ""), (1, "strava-copy", "strava", "replaced by COROS")])
        db.conn.executemany(
            """INSERT INTO tr_run_speed
                   (user_id, external_id, day, bests_json, durs_json, usual_mps)
               VALUES (?, ?, '2026-12-12', ?, ?, 3.0)""",
            [(1, "coros-race", '{"5000": 1078}', '{"420": 2092}'),
             (1, "strava-copy", '{"5000": 1078}', '{"420": 2092}')])

        rows = speed._rows(db, 1, date(2026, 10, 1), date(2026, 12, 17))

        self.assertEqual([row["id"] for row in rows], ["coros-race"])
        model = speed.model_at(rows, date(2026, 12, 17))
        self.assertEqual(model["how"], "from your 5K on Dec 12")

