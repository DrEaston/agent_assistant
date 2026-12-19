import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import routes, triage
from database import Database


class TriageRuleTests(unittest.TestCase):
    def test_deterministic_rules_cover_queue_close_park_and_watching(self):
        reports = [
            {"id": 1, "title": "Unblocked", "status": "in_progress", "after": [8], "history": []},
            {"id": 2, "title": "Shipped", "status": "ready_for_review", "after": [],
             "history": [{"summary": "Merged and live; ready to check."}]},
            {"id": 3, "title": "GPU", "status": "in_progress", "after": [],
             "execution_requirements": ["needs_gpu"], "history": [{"summary": "No runner capability."}]},
            {"id": 4, "title": "Observe", "status": "watching", "after": [], "history": []},
        ]
        got = triage.deterministic(reports, {8: {"id": 8, "status": "watching"}})
        self.assertEqual([(p["action"], p["checked"]) for p in got],
                         [("queue", True), ("close", True), ("park", False), ("keep", False)])

    def test_ai_review_is_strict_unchecked_advice(self):
        provider = mock.Mock()
        provider.structured.return_value = ({"proposals": [
            {"report_id": 7, "action": "close", "reason": "Superseded."},
            {"report_id": 99, "action": "close", "reason": "Unknown."},
        ]}, SimpleNamespace(provider="fake"))
        got, _ = triage.ai_review([{"id": 7, "title": "Old", "status": "open"}], provider)
        self.assertEqual([(p["id"], p["action"], p["checked"]) for p in got], [(7, "close", False)])
        self.assertEqual(provider.structured.call_count, 1)


class TriageRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "triage.db"))
        self.db.init()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add_report(self, title, status="open"):
        report_id = self.db.add_app_feedback_report(title=title, area="Build system", page_url="", page_title="",
                                                    reporter_name="", reporter_email="", raw_feedback=title)
        self.db.connect().execute("UPDATE app_feedback_reports SET status=? WHERE id=?", (status, report_id))
        self.db.conn.commit()
        return report_id

    def test_page_is_free_until_explicit_ai_post(self):
        report_id = self.add_report("Observe", "watching")
        with mock.patch("core.ai.get_provider") as provider:
            page = self.client.get("/apps/issues/now/triage")
            self.assertEqual(page.status_code, 200)
            self.assertIn("cost $0", page.text)
            self.assertIn("Run AI review", page.text)
            self.assertIn(f"#{report_id} Observe", page.text)
            provider.assert_not_called()

    def test_apply_close_changes_only_checked_item(self):
        close_id = self.add_report("Close", "ready_for_review")
        keep_id = self.add_report("Keep", "watching")
        response = self.client.post("/apps/issues/now/triage/apply", data={
            "selected": str(close_id), f"action-{close_id}": "close", f"action-{keep_id}": "close"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(routes.store().report(close_id)["status"], "done")
        self.assertEqual(routes.store().report(keep_id)["status"], "watching")

    def test_queue_uses_existing_start_gate(self):
        dep = self.add_report("Dependency", "watching")
        report_id = self.add_report("Queued", "in_progress")
        routes.store().set_order(report_id, after=[dep])
        with mock.patch.object(routes, "start_report", return_value={"started": False, "say": "approval required"}) as start:
            self.client.post("/apps/issues/now/triage/apply", data={
                "selected": str(report_id), f"action-{report_id}": "queue"})
        self.assertEqual(routes.store().report(report_id)["after"], [])
        start.assert_called_once_with(report_id)

    def test_now_has_one_section_button_and_no_row_actions(self):
        request = SimpleNamespace(url=SimpleNamespace(path="/apps/issues/now"))
        now = {"running": [], "needs": [], "ready": [], "done": [], "pulls": [], "away": [], "runs": [],
               "backlog": {"items": [{"id": 5, "title": "Held", "url": "/apps/issues/5",
                                        "kind": "blocked", "reason": "Waiting"}],
                           "counts": {}, "forecast": {"order": [], "chart": None, "label": "", "estimates_from": 0}}}
        html = routes.render("studio_now.html", request, now=now, builds_ready=True, stuck=[],
                             always_on={"on": False, "paused": ""}, lanes=[]).body.decode()
        self.assertEqual(html.count("Triage held items"), 1)
