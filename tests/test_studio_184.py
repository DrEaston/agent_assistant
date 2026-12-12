"""Studio #184: one check-in per run and per run session; linked COROS and Strava copies are one run."""

import calendar
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from apps.trainer import connector, recovery, routes, sessions, strava
from core.notify.store import NotifyStore
from database import Database, reset_current_user_id, set_current_user_id

DAY = date(2026, 12, 12)


def at(hhmm):
    """A Unix time for DAY at hh:mm (tests run with the app's time zone set to UTC)."""
    h, m = (int(x) for x in hhmm.split(":"))
    return calendar.timegm(datetime(DAY.year, DAY.month, DAY.day, h, m).timetuple())


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-184.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        strava.Sync(self.db)._conn()  # the log's added columns (started_at_local, strava_external_id, ...)
        self.notify = NotifyStore(self.db)
        self.runs = []
        for patcher in (mock.patch.object(recovery.speed, "recent", side_effect=lambda *a, **k: list(self.runs)),
                        mock.patch.dict(os.environ, {"APP_TIMEZONE": "UTC"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def workout(self, source, external_id, start, seconds, linked="", replaced=False, title="Morning Run"):
        conn = self.db.connect()
        workout_id = conn.execute(
            "INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, workout_category, "
            "title, started_at, started_at_local, elapsed_time_seconds, moving_time_seconds, distance_meters, "
            "strava_external_id, strava_deleted_at) VALUES (?, ?, ?, 'Run', 'run', ?, ?, ?, ?, ?, 5000, ?, ?)",
            (source, external_id, self.user, title, DAY.isoformat(), f"{DAY.isoformat()}T{start}:00", seconds,
             seconds, linked, "replaced by COROS" if replaced else "")).lastrowid
        self.db._commit()
        return workout_id

    def recent(self, external_id, workout_id, kinds=(), points=0, summary=""):
        return {"id": external_id, "workout_id": workout_id, "day": DAY.isoformat(), "summary": summary,
                "efforts": [{"kind": k} for k in kinds], "points": points}

    def check(self, hhmm):
        return recovery.check(self.db, self.notify, self.user, today=DAY, now=at(hhmm))

    def checkins(self):
        rows = self.db.connect().execute("SELECT * FROM tr_recovery_checkins ORDER BY id").fetchall()
        return [dict(r, ids=sorted(json.loads(r["run_ids"]))) for r in rows]


class Studio184CheckinTests(_Setup):
    def test_studio_184_answered_strava_copy_is_not_asked_again_for_its_coros_copy(self):
        strava_id = self.workout("strava", "21313098128", "06:00", 2400, replaced=True)
        self.runs = [self.recent("21313098128", strava_id, ["tempo"], 160, "tempo")]
        self.assertIsNotNone(self.check("08:00"))
        recovery.save(self.db, self.notify, self.user, "Ok. Arch a little sore at the start.")
        coros_id = self.workout("coros", "482386176175538377", "06:00", 2400, linked="21313098128")
        self.runs = [self.recent("482386176175538377", coros_id, ["tempo"], 160, "tempo")]
        self.assertIsNone(self.check("10:00"))
        self.assertEqual(len(self.checkins()), 1)

    def test_studio_184_race_day_is_one_checkin_covering_warmup_race_and_cooldown(self):
        warm = self.workout("coros", "w", "06:26", 2700)
        self.runs = [self.recent("w", warm, ["stride"] * 4, 160, "4 strides")]
        self.assertIsNone(self.check("07:20"))  # the warm-up just ended: wait for the rest of the session
        race = self.workout("coros", "r", "07:15", 1100, title="Turkey 5K race")
        cool = self.workout("coros", "c", "07:37", 1980)
        self.runs = [self.recent("c", cool), self.recent("r", race, ["mile"] * 3, 260, "3 × mile"),
                     self.recent("w", warm, ["stride"] * 4, 160, "4 strides")]
        self.assertIsNone(self.check("08:00"))  # the cool-down ended at 08:10
        question = self.check("09:30")
        self.assertEqual(question, "How did today's race feel? A one-line or voice note is enough.")
        self.assertEqual([c["ids"] for c in self.checkins()], [["c", "r", "w"]])
        self.assertEqual(len(self.notify.posted(self.user)), 1)
        self.assertIsNone(self.check("10:30"))

    def test_studio_184_a_late_piece_joins_the_open_question_without_a_second_push(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo 3.0 mi")]
        self.check("09:00")
        cool = self.workout("coros", "cool", "07:35", 900)
        self.runs.insert(0, self.recent("cool", cool))
        self.assertIsNone(self.check("09:20"))
        [checkin] = self.checkins()
        self.assertEqual(checkin["ids"], ["cool", "main"])
        self.assertIn("2 runs", checkin["question"])
        self.assertEqual(len(self.notify.posted(self.user)), 1)

    def test_studio_184_his_answer_covers_a_piece_that_arrives_afterwards(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo")]
        self.check("09:00")
        recovery.save(self.db, self.notify, self.user, "Felt strong.")
        cool = self.workout("coros", "cool", "07:35", 900)
        self.runs.insert(0, self.recent("cool", cool, ["tempo"], 160, "tempo"))
        self.assertIsNone(self.check("10:00"))
        [checkin] = self.checkins()
        self.assertEqual((checkin["ids"], checkin["answer"]), (["cool", "main"], "Felt strong."))

    def test_studio_184_a_stray_question_about_an_answered_session_goes_away(self):
        main = self.workout("coros", "main", "07:00", 1800)
        self.runs = [self.recent("main", main, ["tempo"], 160, "tempo")]
        self.check("09:00")
        recovery.save(self.db, self.notify, self.user, "Felt strong.")
        cool = self.workout("coros", "cool", "07:35", 900)
        conn = recovery.ensure(self.db)  # asked before sessions existed (Dec 12, check-in 13)
        conn.execute("INSERT INTO tr_recovery_checkins (user_id, asked_at, run_ids, question) VALUES (?, ?, ?, ?)",
                     (self.user, at("09:30"), '["cool"]', "How did today's run feel?"))
        self.db._commit()
        self.notify.post(self.user, "trainer", "recovery:2", "How did today's run feel?", kind="recovery")
        self.runs.insert(0, self.recent("cool", cool, ["tempo"], 160, "tempo"))
        self.assertIsNone(self.check("10:00"))
        first, stray = self.checkins()
        self.assertEqual(first["ids"], ["cool", "main"])
        self.assertIsNotNone(stray["closed_at"])
        self.assertEqual(self.notify.posted(self.user), [])

    def test_studio_184_runs_hours_apart_are_separate_sessions(self):
        self.assertEqual(len(sessions.group([
            {"start": datetime(2026, 12, 12, 6), "end": datetime(2026, 12, 12, 6, 40)},
            {"start": datetime(2026, 12, 12, 17), "end": datetime(2026, 12, 12, 17, 30)}])), 2)


class Studio184ReflectionTests(_Setup):
    def setUp(self):
        super().setUp()
        self.saved_state = dict(routes._state)
        routes._state.clear()
        routes._state["db"] = self.db
        self.token = set_current_user_id(self.user)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved_state)
        super().tearDown()

    def notes(self):
        return {row["external_id"]: row["notes"] for row in self.db.connect().execute(
            "SELECT w.external_id, r.notes FROM trainer_run_reflections r JOIN trainer_imported_workouts w "
            "ON w.id = r.imported_workout_id")}

    def test_studio_184_one_note_lands_on_every_run_of_the_race_session(self):
        self.workout("coros", "w", "06:26", 2700, linked="sw")
        self.workout("strava", "sw", "06:26", 2700, replaced=True)
        self.workout("coros", "r", "07:15", 1100, linked="sr")
        self.workout("strava", "sr", "07:15", 1100, replaced=True)
        self.workout("coros", "c", "07:37", 1980)
        connector.save_run_reflection({"date": DAY.isoformat(), "note": "Raced 5K, cramp in mile 2."})
        self.assertEqual(self.notes(), {k: "Raced 5K, cramp in mile 2." for k in ("w", "r", "c")})

    def test_studio_184_two_sessions_need_a_time_to_choose(self):
        self.workout("coros", "am", "06:00", 1800)
        self.workout("coros", "pm", "17:00", 1800)
        with self.assertRaises(connector.ToolError):
            connector.save_run_reflection({"date": DAY.isoformat(), "note": "Easy."})
        connector.save_run_reflection({"date": DAY.isoformat(), "time": "17:05", "note": "Easy."})
        self.assertEqual(self.notes(), {"pm": "Easy."})


if __name__ == "__main__":
    unittest.main()
