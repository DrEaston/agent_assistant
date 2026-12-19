"""Studio #256 capstone flow regressions."""
import tempfile
import unittest
from pathlib import Path

from apps.trainer import recovery, speed, sprint_load, strava
from database import Database
from tests.test_studio_189 import BESTS, STRIDES, packed
import json


class Studio256Tests(unittest.TestCase):
    def test_warning_results_never_guess_a_missing_outcome(self):
        db = Database(str(Path(tempfile.mkdtemp()) / "sprint256.db")); db.init()
        user = db.create_user("sprint256@example.com", "Runner", "x", "admin")
        strava.Sync(db)._conn(); speed.ensure(db)
        conn = db.connect()
        conn.execute("INSERT INTO trainer_imported_workouts (source,external_id,user_id,activity_type,started_at_local) VALUES ('coros','warned',?,'Run','2026-12-15T07:00:00')", (user,))
        conn.execute("INSERT INTO tr_run_speed (user_id,external_id,day,version,series,best5_mps,usual_mps,bests_json) VALUES (?,'warned','2026-12-15',?,?,5.3,2.8,?)", (user, speed.VERSION, packed(STRIDES), json.dumps(BESTS)))
        db._commit(); sprint_load.refresh(db, user)
        db.connect().execute("UPDATE tr_sprint_load_v1 SET recovery_warning=1,warning_reason='High leg stress'")
        db._commit()
        self.assertEqual(recovery.warning_outcomes(db, user), [{"day":"2026-12-15","reason":"High leg stress","outcome":"unknown"}])


if __name__ == "__main__": unittest.main()
