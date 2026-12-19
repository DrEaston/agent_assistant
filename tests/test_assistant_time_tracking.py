import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from apps.assistant.time_tracking import TimeStore
from apps.assistant import connector
from apps.assistant.diligence.store import DiligenceStore
from database import Database, reset_current_user_id, set_current_user_id


class AssistantTimeTrackingTests(unittest.TestCase):
    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = Database(self.path)
        self.db.init()
        self.token = set_current_user_id(1)
        self.project = self.db.add_project("Time test")
        self.first = self.db.add_recommended_action(self.project, "First")
        self.second = self.db.add_recommended_action(self.project, "Second")
        self.store = TimeStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        self.db.close()

    def test_estimates_logs_and_calibration_roll_up(self):
        self.store.set_estimate(self.project, self.first, 2)
        self.store.set_estimate(self.project, self.second, 4)
        self.store.log(self.project, 3, self.first)
        self.store.log(self.project, 6, self.second)
        self.db.mark_recommended_action_complete(self.first)
        self.assertIsNone(self.store.rollup(self.project)["calibration_factor"])
        self.db.mark_recommended_action_complete(self.second)
        result = self.store.rollup(self.project)
        self.assertEqual(9, result["logged_total"])
        self.assertEqual(1.5, result["calibration_factor"])
        self.assertEqual(2, result["calibration_samples"])

    def test_this_week_excludes_older_logs_and_users_are_isolated(self):
        old = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        self.store.log(self.project, 2, self.first, logged_at=old)
        self.store.log(self.project, .5, self.first)
        other = set_current_user_id(2)
        try:
            self.store.log(self.project, 8, self.first)
            self.assertEqual(8, self.store.rollup(self.project)["logged_total"])
        finally:
            reset_current_user_id(other)
        result = self.store.rollup(self.project)
        self.assertEqual(2.5, result["logged_total"])
        self.assertEqual(.5, result["logged_this_week"])

    def test_rejects_wrong_project_action_and_invalid_hours(self):
        other = self.db.add_project("Other")
        with self.assertRaises(ValueError):
            self.store.log(other, 1, self.first)
        with self.assertRaises(ValueError):
            self.store.log(self.project, 0, self.first)

    def test_connector_estimate_and_rollups_are_additive(self):
        connector.configure(self.db)
        added = connector.add_action({"project_id": self.project, "action": "Estimated", "estimated_hours": 1.5})
        self.store.log(self.project, .5, added["id"])
        result = connector.get_project({"project_id": self.project})
        action = next(a for a in result["actions"] if a["id"] == added["id"])
        self.assertEqual(1.5, action["estimated_hours"])
        self.assertEqual(.5, action["logged_hours"])
        self.assertEqual(.5, result["time"]["logged_total"])

    def test_diligence_average_counts_only_completed_memos(self):
        diligence = DiligenceStore(self.db)
        conn = diligence._conn()
        conn.execute("INSERT INTO diligence_notes (user_id,nct_id,biology) VALUES (1,'NCT12345678','memo')")
        conn.execute("INSERT INTO diligence_notes (user_id,nct_id) VALUES (1,'NCT87654321')")
        self.db._commit()
        self.store.log(None, 2, diligence_nct_id="NCT12345678")
        self.store.log(None, 1, diligence_nct_id="NCT12345678")
        self.store.log(None, 9, diligence_nct_id="NCT87654321")
        self.assertEqual({"average_hours_per_memo": 3.0, "timed_memos": 1}, self.store.diligence_average())
