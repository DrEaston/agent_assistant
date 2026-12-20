"""Studio #256 warning/outcome results regressions."""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from apps.trainer import recovery, routes, speed, sprint_load, strava
from core.notify.store import NotifyStore
from database import Database
from tests.test_studio_189 import BESTS, EASY, STRIDES, packed


class Studio256SprintLoadClockTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "sprint256.db"))
        self.db.init()
        self.user = self.db.create_user("sprint256@example.com", "Runner", "x", "admin")
        strava.Sync(self.db)._conn()
        speed.ensure(self.db)
        self.saved = dict(routes._state)
        routes._state.update({"db": self.db})

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)

    def add(self, external_id, day, segments):
        conn = self.db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts (source, external_id, user_id, activity_type, "
                     "started_at_local) VALUES ('coros', ?, ?, 'Run', ?)", (external_id, self.user, day + "T07:00:00"))
        conn.execute("INSERT INTO tr_run_speed (user_id, external_id, day, version, series, best5_mps, usual_mps, "
                     "bests_json) VALUES (?, ?, ?, ?, ?, 5.3, 2.8, ?)",
                     (self.user, external_id, day, speed.VERSION, packed(segments), json.dumps(BESTS)))
        conn.commit()

    def scored(self):
        return [r["external_id"] for r in sprint_load.rows(self.db, self.user)]

    def test_studio_256_a_new_watch_run_is_scored_once_and_only_when_new(self):
        self.add("c1", "2026-12-01", STRIDES)
        first = routes.score_sprint_load(self.user)
        self.assertEqual(first["runs"], 1)
        self.assertEqual(self.scored(), ["c1"])
        self.assertIsNone(routes.score_sprint_load(self.user))
        self.add("c2", "2026-12-15", EASY)
        self.assertEqual(routes.score_sprint_load(self.user)["runs"], 2)
        self.assertEqual(self.scored(), ["c1", "c2"])

    def test_studio_256_the_coros_clock_scores_runs_it_just_took_in(self):
        fake = mock.Mock()
        fake.connected_users.return_value = [self.user]
        fake.sync.side_effect = lambda user_id, force=False: self.add("c-new", "2026-12-15", STRIDES)
        with mock.patch.object(routes, "coros_client", return_value=fake), mock.patch.object(routes, "sync"):
            self.assertEqual(routes.coros_clock_tick(budget_seconds=60), 1)
        self.assertEqual(self.scored(), ["c-new"])

    def test_studio_256_the_hourly_trainer_clock_scores_new_runs(self):
        self.add("c1", "2026-12-01", STRIDES)
        with mock.patch.object(routes, "sync"), mock.patch.object(routes.speed, "fill"), \
                mock.patch.object(routes, "check_in"):
            routes.tick(self.user)
        self.assertEqual(self.scored(), ["c1"])

    def test_studio_256_a_scoring_failure_never_stops_the_clock(self):
        with mock.patch.object(routes.sprint_load, "refresh", side_effect=RuntimeError("boom")):
            self.assertIsNone(routes.score_sprint_load(self.user))

    def test_studio_256_warning_waits_until_next_morning_then_asks_once(self):
        self.add("warned", "2026-12-19", STRIDES)
        sprint_load.ensure(self.db)
        self.db.connect().execute(
            "INSERT OR REPLACE INTO tr_sprint_load_v1 "
            "(user_id, external_id, day, version, recovery_warning) VALUES (?, ?, ?, ?, 1)",
            (self.user, "warned", "2026-12-19", sprint_load.VERSION))
        self.db._commit()
        run = {"id": "warned", "day": "2026-12-19", "summary": "hard run", "points": 40,
               "efforts": [], "end": None, "workout_id": None}
        notify = NotifyStore(self.db)
        with mock.patch.object(recovery.speed, "recent", return_value=[run]), \
                mock.patch.object(recovery, "has_active_injury", return_value=False), \
                mock.patch.object(recovery.sessions, "aliases", return_value={}), \
                mock.patch.object(recovery.sessions, "session_of", return_value=None):
            self.assertIsNone(recovery.check(self.db, notify, self.user, today=date(2026, 12, 19), now=1))
            question = recovery.check(self.db, notify, self.user, today=date(2026, 12, 20), now=2)
            self.assertEqual(question, "How are you feeling this morning after yesterday's run? "
                                       "A one-line or voice note is enough.")
            self.assertIsNone(recovery.check(self.db, notify, self.user, today=date(2026, 12, 20), now=3))
        row = recovery.open_checkin(self.db, self.user)
        self.assertEqual((row["trigger"], json.loads(row["run_ids"])), ("recovery_warning", ["warned"]))


class Studio256ResultsTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(str(Path(tempfile.mkdtemp()) / "studio256.db"))
        self.db.init()
        self.user = self.db.create_user("runner@example.com", "Runner", "x", "admin")
        sprint_load.ensure(self.db)
        recovery.ensure(self.db)

    def warning(self, external_id, day, reason="High leg stress"):
        self.db.connect().execute(
            "INSERT INTO tr_sprint_load_v1 (user_id, external_id, day, source, version, recovery_warning, warning_reason) "
            "VALUES (?, ?, ?, 'coros', ?, 1, ?)",
            (self.user, external_id, day, sprint_load.VERSION, reason),
        )
        self.db._commit()

    def answer(self, external_id, local_when, read):
        stamp = local_when.replace(tzinfo=ZoneInfo("America/Phoenix")).timestamp()
        self.db.connect().execute(
            "INSERT INTO tr_recovery_checkins (user_id, asked_at, trigger, run_ids, question, answered_at, answer, read) "
            "VALUES (?, ?, 'recovery_warning', ?, 'How are you feeling?', ?, 'Recorded answer', ?)",
            (self.user, stamp - 60, json.dumps([external_id]), stamp, read),
        )
        self.db._commit()

    def test_missing_answer_is_unknown_and_next_morning_answer_is_used(self):
        self.warning("answered", "2026-12-18")
        self.warning("missing", "2026-12-19")
        self.answer("answered", datetime(2026, 12, 19, 7, 30), "fresh")

        self.assertEqual(recovery.warning_outcomes(self.db, self.user), [
            {"day": "2026-12-19", "reason": "High leg stress", "outcome": "unknown"},
            {"day": "2026-12-18", "reason": "High leg stress", "outcome": "fresh"},
        ])

    def test_late_answer_is_not_guessed_as_next_day_outcome(self):
        self.warning("late", "2026-12-18")
        self.answer("late", datetime(2026, 12, 20, 7, 30), "sore")
        self.assertEqual(recovery.warning_outcomes(self.db, self.user)[0]["outcome"], "unknown")


if __name__ == "__main__":
    unittest.main()
