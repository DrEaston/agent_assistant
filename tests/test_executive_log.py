"""The decision log (Studio #81): Always on's picks and their outcomes are recorded as data."""

import json
import tempfile
import unittest
from pathlib import Path

from apps.assistant import pages, project_builds
from core.executive import store
from database import Database, reset_current_user_id, set_current_user_id


class ExecutiveLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "e.db"))
        self.db.init()
        self.token = set_current_user_id(1)

    def tearDown(self):
        reset_current_user_id(self.token)
        self.tmp.cleanup()

    def row(self):
        return dict(store._conn(self.db).execute("SELECT * FROM executive_decisions ORDER BY id DESC").fetchone())

    def test_studio_081_pick_then_approval_then_outcome(self):
        store.log_decision(self.db, "project", 7, "project 7", [{"kind": "project", "id": 7}], "ready", {"running": 0})
        self.assertTrue(store.record_approval(self.db, "project", 7, "answered"))
        self.assertTrue(store.record_outcome(self.db, "project", 7, "asked", "needs a choice"))
        r = self.row()
        self.assertEqual((r["approval"], r["outcome"], r["blocker"]), ("answered", "asked", "needs a choice"))
        self.assertEqual(json.loads(r["candidates"]), [{"kind": "project", "id": 7}])
        self.assertFalse(store.record_outcome(self.db, "project", 7, "failed"))  # already closed
        self.assertEqual(store.count(self.db), 1)

    def test_bad_outcome_and_no_user_are_ignored(self):
        store.log_decision(self.db, "report", 1, "report 1", [], "x")
        self.assertFalse(store.record_outcome(self.db, "report", 1, "bogus"))
        reset_current_user_id(self.token)
        self.token = set_current_user_id(0)
        self.assertIsNone(store.log_decision(self.db, "report", 2, "report 2", [], "x"))

    def test_project_reply_closes_the_row(self):
        store.log_decision(self.db, "project", 3, "project 3", [], "ready")

        class Board:
            def set_waiting(self, *a): pass
            def report(self, *a): pass
            def ask(self, *a): pass

        project_builds.apply_reply(self.db, Board(), None, 3, {"note": "done"})
        self.assertEqual(self.row()["outcome"], "finished")

    def test_assistant_home_shows_the_decision_count(self):
        page = pages.home_page(todos=[], done=[], projects=[],
                               reading={"want": 0, "reading": 0, "read": 0}, decision_count=1)
        self.assertIn("Decision log: 1 choice recorded", page.body.decode())


if __name__ == "__main__":
    unittest.main()
