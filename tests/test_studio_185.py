"""Studio #185: a race shows its three times: measured (watch), converted (to the race distance) and official."""

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from apps.trainer import connector, race_result, recovery, routes, strava
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id

DAY = date(2026, 12, 12)


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-185.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        strava.Sync(self.db)._conn()  # the log's added columns (started_at_local, strava_external_id, ...)
        env = mock.patch.dict(os.environ, {"APP_TIMEZONE": "UTC"})
        env.start()
        self.addCleanup(env.stop)
        self.old_db = routes._state.get("db")
        routes._state["db"] = self.db
        self.token = set_current_user_id(self.user)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state["db"] = self.old_db
        self.tmp.cleanup()

    def workout(self, external_id, start, metres, seconds, source="coros", linked="", title="Morning Run"):
        conn = self.db.connect()
        workout_id = conn.execute(
            "INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, workout_category, "
            "title, started_at, started_at_local, elapsed_time_seconds, moving_time_seconds, distance_meters, "
            "strava_external_id) VALUES (?, ?, ?, 'Run', 'run', ?, ?, ?, ?, ?, ?, ?)",
            (source, external_id, self.user, title, DAY.isoformat(), f"{DAY.isoformat()}T{start}:00", seconds,
             seconds, metres, linked)).lastrowid
        self.db._commit()
        return workout_id

    def race_day(self, answer="Raced 5k. Had a tummy cramp in mile 2."):
        """Dec 12: warm-up, the 5K race (5,084 m in 18:17), cool-down, and his check-in answer."""
        self.workout("warm", "06:30", 3108.5, 1080)
        self.race_id = self.workout("482402901044527104", "07:00", 5084, 1096.77)
        self.workout("cool", "07:25", 2400, 900)
        if answer is not None:
            conn = self.db.connect()
            conn.execute(recovery.SCHEMA)
            conn.execute("INSERT INTO tr_recovery_checkins (user_id, run_ids, answer) VALUES (?, ?, ?)",
                         (self.user, json.dumps(["warm", "482402901044527104", "cool"]), answer))
            self.db._commit()

    def summary(self):
        return race_result.for_run(self.db, self.user, DAY.isoformat(), "482402901044527104")


class Studio185MathTests(unittest.TestCase):
    def test_studio_185_snaps_and_converts_to_the_race_distance(self):
        self.assertEqual(race_result.snap(5084), ("5K", 5000.0))
        self.assertEqual(race_result.snap(1640)[0], "mile")
        self.assertIsNone(race_result.snap(6400))  # not within 5% of a standard distance
        self.assertEqual(race_result.clock(int(race_result.converted_seconds(1096.77, 5084, 5000))), "17:58")
        self.assertEqual(race_result.parse_time("1:23:45"), 5025)
        self.assertIsNone(race_result.parse_time("18:75"))

    def test_studio_185_official_time_from_his_words_only_near_the_watch_time(self):
        self.assertEqual(race_result.official_from_text("Official 18:10, happy with it", 1097), 1090)
        self.assertEqual(race_result.official_from_text("I had 18:17", 1097), 1097)
        self.assertIsNone(race_result.official_from_text("I had 5:50 pace", 1097))  # a pace isn't the result


class Studio185RaceTests(_Setup):
    def test_studio_185_race_session_shows_converted_and_watch_times(self):
        self.race_day()
        race = self.summary()
        self.assertEqual(race["id"], "482402901044527104")  # the race, not the warm-up or cool-down
        self.assertEqual((race["race"], race["converted"], race["watch_km"], race["watch_time"]),
                         ("5K", "17:58", "5.08", "18:17"))
        self.assertIsNone(race["official"])
        self.assertIsNone(race["certified"])
        self.assertEqual(race_result.text(race), "5K equivalent 17:58 (converted) · watch 5.08 km in 18:17")

    def test_studio_185_close_watch_distance_shows_no_converted_time(self):
        self.workout("r", "07:00", 5010, 1097, title="Turkey 5K race")
        race = race_result.for_run(self.db, self.user, DAY.isoformat(), "r")
        self.assertIsNone(race["converted"])
        self.assertEqual(race_result.text(race), "watch 5.01 km in 18:17")

    def test_studio_185_a_run_that_isnt_a_race_shows_nothing(self):
        self.race_day(answer=None)
        self.assertIsNone(self.summary())

    def test_studio_185_official_time_from_a_note_then_a_saved_one_wins(self):
        self.race_day(answer="Raced 5k, official 18:12.")
        race = self.summary()
        self.assertEqual((race["official"], race["official_from"]), ("18:12", "note"))
        race_result.save(self.db, self.user, "482402901044527104", official_seconds=1095)
        race = self.summary()
        self.assertEqual((race["official"], race["official_from"]), ("18:15", "saved"))
        self.assertTrue(race_result.text(race).startswith("5K official 18:15 · 5K equivalent 17:58"))

    def test_studio_185_certified_course_drops_converted_and_counts_extra_watch_distance(self):
        self.race_day()
        race_result.save(self.db, self.user, "482402901044527104", certified=True)
        race = self.summary()
        self.assertTrue(race["certified"])
        self.assertIsNone(race["converted"])
        self.assertEqual(race["extra_m"], 84)
        race_result.save(self.db, self.user, "482402901044527104", certified=None)  # back to unknown
        self.assertEqual(self.summary()["converted"], "17:58")

    def test_studio_185_strava_copy_shares_the_coros_race_result(self):
        self.race_day()
        self.workout("21321500666", "07:00", 5084, 1097, source="strava")
        self.db.connect().execute("UPDATE trainer_imported_workouts SET strava_external_id = '21321500666' "
                                  "WHERE external_id = '482402901044527104'")
        self.db._commit()
        race_result.save(self.db, self.user, "21321500666", official_seconds=1097)
        self.assertEqual(self.summary()["official"], "18:17")

    def test_studio_185_run_page_form_saves_official_time_and_certified(self):
        self.race_day()
        response = routes.run_race_save("482402901044527104", official="18:17", certified="1")
        self.assertEqual(response.status_code, 303)
        race = self.summary()
        self.assertEqual((race["official"], race["certified"]), ("18:17", True))
        with self.assertRaises(HTTPException):
            routes.run_race_save("482402901044527104", official="fast", certified="")

    def render(self, race):
        r = {"id": "482402901044527104", "title": "Race", "day": DAY, "time": "7:00 AM", "speed_work": None,
             "samples": [], "efforts": [], "hill_reps": [], "bests": [], "groups": []}
        return routes.render("trainer_run.html", title="Race", r=r, current=routes.BASE, page_url="x",
                             checkin_run=None, saved=None, shoe_list=[], feels=routes.shoes.FEELS,
                             run_session=None, race=race, race_here=True).body.decode()

    def test_studio_185_run_page_shows_the_race_result_card(self):
        self.race_day()
        html = self.render(self.summary())
        self.assertIn("Race result", html)
        self.assertIn("5K equivalent <strong>17:58</strong>", html)
        self.assertIn("converted from the watch distance", html)
        self.assertIn("Watch: 5.08 km in 18:17", html)
        self.assertIn('action="/apps/trainer/run/482402901044527104/race"', html)
        self.assertIn("Certified course", html)
        race_result.save(self.db, self.user, "482402901044527104", official_seconds=1097, certified=True)
        html = self.render(self.summary())
        self.assertIn("5K official: 18:17", html)
        self.assertIn("watch read 84 m long (GPS and running wide)", html)
        self.assertNotIn("equivalent", html)


class Studio185ConnectorTests(_Setup):
    def test_studio_185_connector_sets_official_time_by_date(self):
        self.race_day()
        out = connector.set_race_result({"date": "2026-12-12", "official_time": "18:17", "certified": "no"})
        self.assertEqual(out["run_id"], "482402901044527104")
        self.assertEqual(out["race"]["official"], "18:17")
        self.assertFalse(out["race"]["certified"])
        self.assertIn("5K official 18:17", out["line"])
        self.assertIn("trainer_set_race_result", connector.tools().tools)

    def test_studio_185_connector_by_run_id_and_bad_input(self):
        self.race_day(answer=None)  # not called a race yet: naming the run makes it one
        out = connector.set_race_result({"run_id": "482402901044527104", "certified": "yes"})
        self.assertTrue(out["race"]["certified"])
        with self.assertRaises(ToolError):
            connector.set_race_result({"run_id": "482402901044527104", "official_time": "soon"})
        with self.assertRaises(ToolError):
            connector.set_race_result({"date": "2026-12-12"})


if __name__ == "__main__":
    unittest.main()
