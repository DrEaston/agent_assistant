"""Studio #113: reports about something that used to work are flagged as regressions and counted on Now."""

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import connector, routes
from apps.issues.store import StudioStore, looks_like_regression
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.store = StudioStore(self.db)

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, text, title="Report", number=None, created=None):
        report_id = self.db.add_app_feedback_report(title=title, area="Assistant", page_url="", page_title="",
                                                    reporter_name="Curtis", reporter_email="", raw_feedback=text)
        conn = self.db.connect()
        if number:
            conn.execute("UPDATE app_feedback_reports SET id = ? WHERE id = ?", (number, report_id))
            report_id = number
        if created:
            conn.execute("UPDATE app_feedback_reports SET created_at = ? WHERE id = ?", (created, report_id))
        conn.commit()
        return report_id

    def test_studio_113_words_that_mean_it_used_to_work(self):
        for text in ("The Now tab is missing again", "Pushes stopped working yesterday", "It used to show my runs",
                     "We fixed this before and it broke"):
            self.assertTrue(looks_like_regression(text)[0], text)
        for text in ("Add a calendar", "Please try again later", "Build a meal planner"):
            self.assertFalse(looks_like_regression(text)[0], text)
        # an assistant's request: only what he wants counts, not the details quoting old breakages
        relayed = "## What he wants\nA new chart.\n\n## How he'll know it works\nIt shows.\n\n## Details\nThis broke before."
        self.assertFalse(looks_like_regression(relayed)[0])
        # something wrong with what a closed report fixed
        self.assertTrue(looks_like_regression("The timer from #5 is wrong", done_ids={5})[0])
        self.assertFalse(looks_like_regression("The timer from #5 is wrong", done_ids=())[0])

    def test_new_reports_are_flagged_and_old_ones_left_alone(self):
        new = self.add("The shopping list stopped working.")
        plain = self.add("Add a calendar.")
        old = self.add("It broke again.", created="2026-11-01 10:00:00")
        self.assertTrue(self.store.regression(new)["regression"])
        self.assertEqual(self.store.regression(new)["decided_by"], "auto")
        self.assertFalse(self.store.regression(plain)["regression"])
        self.assertFalse(self.store.regression(old)["regression"])
        self.assertEqual(self.store.sweep_regressions(), 0)  # each report is checked once
        history = self.store.report(new)["history"]
        self.assertTrue(any(h.get("action") == "regression" for h in history))

    def test_studio_248_overlapping_sweeps_keep_the_first_regression_result(self):
        report_id = self.add("The shopping list stopped working.")

        def overlapping_sweep(*_args):
            self.db.connect().execute(
                "INSERT INTO studio_regressions (report_id, regression, note, decided_by) "
                "VALUES (?, 1, 'Checked by the overlapping request.', 'auto')",
                (report_id,))
            self.db._commit()
            return True, "This should lose the race."

        with patch("apps.issues.store.looks_like_regression", side_effect=overlapping_sweep):
            self.assertEqual(self.store.sweep_regressions(), 0)

        saved = self.store.regression(report_id)
        self.assertTrue(saved["regression"])
        self.assertEqual(saved["note"], "Checked by the overlapping request.")
        self.assertFalse(any(item.get("action") == "regression" for item in self.store.report(report_id)["history"]))

    def test_simultaneous_report_reads_serialize_the_regression_sweep(self):
        first = self.add("The shopping list stopped working.")
        second = self.add("The meal plan stopped working.")
        start = threading.Barrier(2)
        active = 0
        most_active = 0
        counter_lock = threading.Lock()
        original = looks_like_regression

        def slow_check(*args, **kwargs):
            nonlocal active, most_active
            with counter_lock:
                active += 1
                most_active = max(most_active, active)
            time.sleep(0.03)
            try:
                return original(*args, **kwargs)
            finally:
                with counter_lock:
                    active -= 1

        def read(report_id):
            start.wait()
            return self.store.regression(report_id)

        with patch("apps.issues.store.looks_like_regression", side_effect=slow_check):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(read, (first, second)))

        self.assertEqual(most_active, 1)
        self.assertTrue(all(result["regression"] for result in results))

    def test_the_dec_7_8_four_are_seeded(self):
        for number in (94, 99, 103, 106):
            self.add("A report.", number=number)
        self.assertTrue(self.store.regression(106)["regression"])
        self.assertEqual((self.store.regression(106)["caused_by_report"], self.store.regression(106)["caused_by_pr"]),
                         (101, 269))
        self.assertEqual(self.store.regression(103)["caused_by_pr"], 246)
        self.assertFalse(self.store.regression(99)["regression"])
        summary = self.store.regression_summary()
        self.assertEqual(sorted(item["id"] for item in summary["reports"]), [94, 103, 106])

    def test_he_corrects_the_flag_on_the_report_page(self):
        report_id = self.add("Add a calendar.")
        page = self.client.get(f"/apps/issues/{report_id}").text
        self.assertIn("Not a regression", page)
        self.assertIn("It&#39;s a regression", page)
        self.client.post(f"/apps/issues/{report_id}/regression",
                         data={"regression": "1", "caused_by_report": "#7", "caused_by_pr": "PR 281"})
        flag = self.store.regression(report_id)
        self.assertEqual((flag["regression"], flag["caused_by_report"], flag["caused_by_pr"], flag["decided_by"]),
                         (True, 7, 281, "curtis"))
        self.assertIn("Caused by", self.client.get(f"/apps/issues/{report_id}").text)
        self.client.post(f"/apps/issues/{report_id}/regression", data={"regression": "0"})
        self.assertFalse(self.store.regression(report_id)["regression"])
        self.assertEqual(self.client.post(f"/apps/issues/{report_id}/regression",
                                          data={"regression": "1", "caused_by_report": str(report_id)}).status_code, 400)

    def test_weeks_count_monday_to_sunday_in_phoenix(self):
        a = self.add("It stopped working.", created="2026-12-08 18:00:00")   # Tue, this week
        b = self.add("It stopped working.", created="2026-12-08 05:00:00")   # Mon Dec 7 22:00 Phoenix, this week
        c = self.add("It stopped working.", created="2026-12-07 06:00:00")   # Sun Dec 6 23:00 Phoenix, last week
        summary = self.store.regression_summary(now=datetime(2026, 12, 9, 12, 0))
        self.assertEqual((summary["this_week"], summary["last_week"]), (2, 1))
        self.assertEqual([item["id"] for item in summary["reports"]], [a, b, c])

    def test_now_shows_the_counts_and_list(self):
        self.store.set_regression(self.add("Add a calendar."), True, caused_by_report=3, caused_by_pr=12, by="claude")
        regressions = self.store.regression_summary()
        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        html = routes.render("studio_now.html", request, title="Now",
                             now={"running": [], "ready": [], "needs": [], "done": [], "pulls": []},
                             builds_ready=True, current="/apps/issues/now", stuck=[], regressions=regressions,
                             always_on={"on": True, "paused": "", "background_preference": "codex"}).body.decode()
        for text in ("Regressions", "1 this week", "0 last week", "/apps/issues/3", "pull request #12"):
            self.assertIn(text, html)

    def test_claude_records_what_broke_it(self):
        report_id = self.add("Add a calendar.")
        admin = self.db.create_user("curtis@example.com", "Curtis", "x", "admin")
        token = set_current_user_id(admin)
        try:
            saved = connector.set_regression({"report_id": report_id, "regression": True, "caused_by_pr": 269,
                                              "fixed_by_pr": 281, "note": "The push change opened the wrong page."})
            self.assertEqual((saved["regression"], saved["caused_by_pr"], saved["fixed_by_pr"]), (True, 269, 281))
            got = connector.get_report({"report_id": report_id})["regression"]
            self.assertEqual(got["note"], "The push change opened the wrong page.")
            # leaving a number out keeps it
            connector.set_regression({"report_id": report_id, "regression": True, "caused_by_report": 101})
            self.assertEqual(self.store.regression(report_id)["caused_by_pr"], 269)
            with self.assertRaises(ToolError):
                connector.set_regression({"report_id": report_id})
        finally:
            reset_current_user_id(token)


if __name__ == "__main__":
    unittest.main()
