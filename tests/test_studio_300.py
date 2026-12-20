"""Studio #300: saved COROS catch-up, orphan removal, and threshold-pace exclusions."""

import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from apps.trainer import coros, routes, speed, strava
from database import reset_current_user_id, set_current_user_id
from tests.test_trainer_coros import CorosTests, fit_file


class Studio300Tests(unittest.TestCase):
    def setUp(self):
        CorosTests.setUp(self)

    def connect(self):
        CorosTests.connect(self)

    def test_saved_fit_is_imported_without_a_coros_download_and_replaces_strava(self):
        self.connect()
        start = datetime.now(timezone.utc) - timedelta(days=2)
        data = fit_file(start, seconds=900)
        key = f"coros/{self.user}/SAVED-300.fit"
        self.blobs.put(key, data)
        local = start.replace(tzinfo=None) - timedelta(hours=7)
        self.db.add_trainer_imported_workout(external_id="STRAVA-300", activity_type="Run", workout_category="run",
                                             title="Saved run", started_at=local.date().isoformat(), user_id=self.user)
        strava.Sync(self.db)._conn().execute(
            "UPDATE trainer_imported_workouts SET started_at_local=? WHERE external_id='STRAVA-300'",
            (local.isoformat(timespec="seconds"),))
        self.c._conn().execute(
            "INSERT INTO tr_coros_activities (user_id,label_id,sport_type,day,started_at,fit_key,fit_bytes,fit_at) "
            "VALUES (?, 'SAVED300', 100, ?, ?, ?, ?, '2026-12-19T12:00:00')",
            (self.user, local.date().isoformat(), local.isoformat(), key, len(data)))
        self.db._commit()

        with patch.object(self.c, "_download", side_effect=AssertionError("must use the saved FIT")):
            self.assertEqual(self.c.bring_in(self.user, today=date.today()), 1)
        rows = {r["external_id"]: r for r in self.db.connect().execute(
            "SELECT * FROM trainer_imported_workouts WHERE user_id=?", (self.user,))}
        self.assertEqual(rows["SAVED300"]["strava_external_id"], "STRAVA-300")
        self.assertEqual(rows["STRAVA-300"]["strava_deleted_at"], coros.REPLACED)
        self.assertTrue(self.db.connect().execute(
            "SELECT 1 FROM tr_run_speed WHERE user_id=? AND external_id='SAVED300'", (self.user,)).fetchone())

    def test_orphaned_strava_speed_row_linked_to_coros_is_not_read(self):
        speed.ensure(self.db)
        conn = strava.Sync(self.db)._conn()
        self.db.add_trainer_imported_workout(source="coros", external_id="COROS300", activity_type="Run",
                                             title="Run", started_at="2026-12-12", user_id=self.user)
        conn.execute("UPDATE trainer_imported_workouts SET strava_external_id='GHOST300' "
                     "WHERE user_id=? AND external_id='COROS300'", (self.user,))
        conn.execute("INSERT INTO tr_run_speed (user_id,external_id,day,efforts_json,hist_json,bests_json,durs_json) "
                     "VALUES (?, 'GHOST300', '2026-12-12', '[]', '{}', '{}', '{}')", (self.user,))
        self.db._commit()
        self.assertEqual(speed._rows(self.db, self.user, date(2026, 1, 1)), [])
        self.assertEqual(speed.recent(self.db, self.user), [])

    def test_auto_downhill_and_manual_policy_control_model_without_removing_run(self):
        day = date.today() - timedelta(days=1)
        base = {"id": "run300", "day": day, "usual": 3.0, "best5": 6.0, "hist": {}, "efforts": [],
                "bests": {"5000": 1000}, "durs": {}, "net_elevation_m": -55.0, "net_grade_pct": -1.1,
                "pace_fit_policy": "auto"}
        self.assertIsNone(speed.model_at([base], date.today())["cs"])
        included = dict(base, pace_fit_policy="include")
        self.assertIsNotNone(speed.model_at([included], date.today())["cs"])
        excluded = dict(base, net_elevation_m=5.0, net_grade_pct=0.1, pace_fit_policy="exclude")
        self.assertIsNone(speed.model_at([excluded], date.today())["cs"])

        packed = speed.pack({"time": {"data": [0, 600, 1000]}, "velocity_smooth": {"data": [3, 5, 5]},
                             "distance": {"data": [0, 3000, 5000]}, "altitude": {"data": [100, 70, 45]}})
        speed._store(self.db, self.user, "toggle300", day, packed, 3.0)
        self.assertTrue(speed.set_fit_policy(self.db, self.user, "toggle300", "exclude"))
        row = dict(self.db.connect().execute(
            "SELECT * FROM tr_run_speed WHERE user_id=? AND external_id='toggle300'", (self.user,)).fetchone())
        self.assertEqual(row["pace_fit_policy"], "exclude")
        self.assertLessEqual(row["net_grade_pct"], -1.0)

    def test_run_toggle_route_is_user_scoped(self):
        speed.ensure(self.db)
        self.db.connect().execute("INSERT INTO tr_run_speed (user_id,external_id,day) VALUES (?, 'TOGGLE300', ?)",
                                  (self.user, date.today().isoformat()))
        self.db._commit()
        previous_db = routes._state["db"]
        routes._state["db"] = self.db
        token = set_current_user_id(self.user)
        try:
            response = routes.run_pace_fit("TOGGLE300", "exclude")
        finally:
            reset_current_user_id(token)
            routes._state["db"] = previous_db
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.db.connect().execute(
            "SELECT pace_fit_policy FROM tr_run_speed WHERE user_id=? AND external_id='TOGGLE300'",
            (self.user,)).fetchone()[0], "exclude")

