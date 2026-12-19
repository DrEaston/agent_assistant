"""Studio #256: a new watch run gets its sprint load on the clock, without waiting for a tool to ask for it."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.trainer import routes, speed, sprint_load, strava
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
        self.assertIsNone(routes.score_sprint_load(self.user))   # nothing new: no rebuild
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


if __name__ == "__main__":
    unittest.main()
