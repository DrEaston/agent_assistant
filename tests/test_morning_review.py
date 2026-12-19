import tempfile
import time
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import routes
from apps.issues.store import StudioStore
from database import Database, reset_current_user_id, set_current_user_id


class MorningReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "morning.db"))
        self.db.init()
        self.store = StudioStore(self.db)
        self.store._conn()
        self.db.connect().execute("""CREATE TABLE dieter_chat_builds (
            id INTEGER PRIMARY KEY, user_id INTEGER, report_id INTEGER, pull_request INTEGER, status TEXT,
            outcome TEXT, updated_at REAL, area TEXT, request TEXT)""")
        self.db._commit()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.token = set_current_user_id(7)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title, area):
        return self.db.add_app_feedback_report(title=title, area=area, page_url="/", page_title="",
                                               reporter_name="", reporter_email="", raw_feedback=title)

    def build(self, report_id, area, when=None):
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds VALUES (?,?,?,?,?,?,?,?,?)",
            (report_id, 7, report_id, 700 + report_id, "done", "Shipped the smaller mobile layout.",
             when or time.time(), area, "Build it"))
        self.db._commit()

    def test_groups_recent_work_and_has_empty_state(self):
        empty = self.store.morning_review(7)
        self.assertEqual((empty["groups"], empty["checkins"]), ([], []))
        kitchen = self.report("Recipe cards", "Kitchen / Recipes")
        trainer = self.report("Training summary", "Trainer")
        self.build(kitchen, "Kitchen / Recipes")
        self.build(trainer, "Trainer")
        morning = self.store.morning_review(7)
        self.assertEqual([group["name"] for group in morning["groups"]], ["Kitchen", "Trainer"])
        self.assertEqual(len(morning["items"]), 2)

    def test_checked_prompt_stays_hidden_until_newer_build(self):
        report = self.report("Recipe cards", "Kitchen / Recipes")
        self.build(report, "Kitchen / Recipes", 1000)
        prompt = self.store.morning_review(7, now=1100)["checkins"][0]
        self.store.check_morning_prompt(7, prompt["key"], prompt["version"])
        self.assertEqual(self.store.morning_review(7, now=1100)["checkins"], [])
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at=1050 WHERE id=?", (report,))
        self.db._commit()
        self.assertEqual(len(self.store.morning_review(7, now=1100)["checkins"]), 1)

    def test_route_renders_and_checked_action_redirects(self):
        report = self.report("Studio polish", "Build system")
        self.build(report, "Build system")
        page = self.client.get("/apps/issues/morning")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Morning review", page.text)
        self.assertIn("Studio polish", page.text)
        response = self.client.post("/apps/issues/morning/checked", data={"key": "studio-security", "version": "1"}, follow_redirects=False)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/apps/issues/morning"))


if __name__ == "__main__":
    unittest.main()
