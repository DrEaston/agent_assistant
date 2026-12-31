import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch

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
        self.enterContext(patch.dict(connector._state))
        connector.configure(self.db)

    def tearDown(self):
        reset_current_user_id(self.token)
        self.db.conn.close()
        os.remove(self.path)

    def test_project_reads_leave_overlapping_note_writes_to_the_writer(self):
        start = Barrier(4)

        def lookup():
            start.wait(timeout=10)
            return connector.get_project({"project_id": self.project})

        def read_together():
            pending = [readers.submit(copy_context().run, lookup) for _ in range(start.parties)]
            return [future.result(timeout=15) for future in pending]

        conn = self.db.connect()
        with ThreadPoolExecutor(max_workers=start.parties) as readers:
            # The first requests also have to initialize the lazy tables.
            for result in read_together():
                self.assertEqual(0, result["time"]["logged_total"])
            self.store.set_estimate(self.project, self.first, 2)
            self.store.log(self.project, 1.25, self.first)
            for i in range(5):
                self.store.log(self.project, .25, self.second)
                # Pause between INSERT and commit so every lookup overlaps a write.
                conn.execute("INSERT INTO notes (project_id, content) VALUES (?, ?)",
                             (self.project, f"note {i}"))
                for result in read_together():
                    actions = {a["id"]: a for a in result["actions"]}
                    self.assertEqual(2, actions[self.first]["estimated_hours"])
                    self.assertEqual(1.25, actions[self.first]["logged_hours"])
                    self.assertEqual(.25 * (i + 1), actions[self.second]["logged_hours"])
                    self.assertEqual(1.25 + .25 * (i + 1), result["time"]["logged_total"])
                self.assertTrue(conn.in_transaction, "A project lookup committed the pending note")
                self.db._commit()

        with closing(sqlite3.connect(self.path)) as check:
            notes = check.execute("SELECT content FROM notes WHERE project_id=? ORDER BY id", (self.project,))
            self.assertEqual([f"note {i}" for i in range(5)], [row[0] for row in notes])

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
