"""Studio #377: an Ask Dieter run reflection also answers its recovery check-in."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.trainer import connector, recovery, routes
from database import Database, reset_current_user_id, set_current_user_id


class Studio377RunCheckinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-377.db"))
        self.db.init()
        self.user = self.db.create_user("owner@example.test", "Owner", "x", role="admin")
        self.saved_state = dict(routes._state)
        routes._state.clear()
        routes._state["db"] = self.db
        self.token = set_current_user_id(self.user)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved_state)
        self.tmp.cleanup()

    def add_run(self, external_id, day="2026-12-23"):
        return self.db.add_trainer_imported_workout(
            source="coros", external_id=external_id, activity_type="Run", workout_category="run",
            title="Hard run", started_at=f"{day}T07:00:00Z", distance_meters=5000,
            user_id=self.user)

    def open_checkin(self, external_id):
        conn = recovery.ensure(self.db)
        checkin_id = conn.execute(
            "INSERT INTO tr_recovery_checkins (user_id, asked_at, trigger, run_ids, question) "
            "VALUES (?, ?, 'big_effort', ?, 'How did the run feel?')",
            (self.user, time.time(), json.dumps([external_id]))).lastrowid
        self.db._commit()
        return checkin_id

    @mock.patch("core.notify.routes.store", return_value=None)
    def test_reflection_answers_the_open_checkin_for_the_same_run(self, _notify):
        self.add_run("run-377")
        checkin_id = self.open_checkin("run-377")

        connector.save_run_reflection({"date": "2026-12-23", "note": "Legs felt good after a hard run."})

        row = self.db.connect().execute(
            "SELECT answer, answered_at FROM tr_recovery_checkins WHERE id = ?", (checkin_id,)).fetchone()
        self.assertEqual(row["answer"], "Legs felt good after a hard run.")
        self.assertIsNotNone(row["answered_at"])
        self.assertIsNone(recovery.open_checkin(self.db, self.user))

    @mock.patch("core.notify.routes.store", return_value=None)
    def test_reflection_does_not_answer_a_checkin_for_another_run(self, _notify):
        self.add_run("run-377")
        checkin_id = self.open_checkin("another-run")

        connector.save_run_reflection({"date": "2026-12-23", "note": "This belongs to this run."})

        row = self.db.connect().execute(
            "SELECT answer, answered_at FROM tr_recovery_checkins WHERE id = ?", (checkin_id,)).fetchone()
        self.assertEqual(row["answer"], "")
        self.assertIsNone(row["answered_at"])

    @mock.patch("apps.trainer.recovery.speed.recent")
    @mock.patch("apps.trainer.recovery.big_runs")
    @mock.patch("apps.trainer.recovery.has_active_injury", return_value=False)
    @mock.patch("apps.trainer.recovery._warning_runs", return_value={})
    def test_scheduler_repairs_an_existing_reflection_with_an_open_checkin(
            self, _warnings, _active, big_runs, recent):
        workout_id = self.add_run("run-377")
        checkin_id = self.open_checkin("run-377")
        from apps.trainer import shoes
        shoes.ShoeStore(self.db).save(workout_id, note="The saved answer from Ask Dieter.")
        run = {"id": "run-377", "workout_id": workout_id, "day": "2026-12-23",
               "efforts": [], "points": 200, "summary": "hard run"}
        recent.return_value = [run]
        big_runs.return_value = [run]

        recovery.check(self.db, None, self.user, today=__import__("datetime").date(2026, 12, 24))

        row = self.db.connect().execute(
            "SELECT answer, answered_at FROM tr_recovery_checkins WHERE id = ?", (checkin_id,)).fetchone()
        self.assertEqual(row["answer"], "The saved answer from Ask Dieter.")
        self.assertIsNotNone(row["answered_at"])


if __name__ == "__main__":
    unittest.main()
