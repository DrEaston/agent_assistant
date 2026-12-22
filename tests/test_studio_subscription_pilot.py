"""Studio #349 owner-only, fail-closed question conversation surface."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import routes
from apps.issues.store import StudioStore
from database import Database


class StudioSubscriptionPilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        report = self.db.add_app_feedback_report(title="Decision", area="Assistant", page_url="/apps/issues",
                                                 page_title="Studio", reporter_name="Owner", reporter_email="",
                                                 raw_feedback="A synthetic report")
        self.question = StudioStore(self.db).ask(report, "Which choice should I make?", ["First", "Second"],
                                                 "First", "A little context", "claude",
                                                 recommended_why="It is reversible.")

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    @mock.patch.object(routes, "_user_id", return_value=1)
    def test_panel_is_in_place_and_open_is_deterministic(self, _user):
        page = self.client.get("/apps/issues/questions")
        self.assertIn("Send read-only question", page.text)
        self.assertIn("ChatGPT / Codex — unavailable", page.text)
        self.assertNotIn("window.dieterAsk.ask", page.text)
        opened = self.client.post(f"/apps/issues/questions/{self.question['id']}/conversation/open").json()
        self.assertTrue(opened["ok"])
        self.assertIn("Which choice should I make?", opened["explanation"])
        self.assertIn("It is reversible.", opened["explanation"])

    @mock.patch.object(routes, "_user_id", return_value=1)
    def test_explicit_send_fails_closed_without_paid_fallback_or_write(self, _user):
        opened = self.client.post(f"/apps/issues/questions/{self.question['id']}/conversation/open").json()
        with mock.patch("apps.issues.routes.answer_question") as answer, \
             mock.patch("core.connector.chat.answer") as paid:
            response = self.client.post(f"/apps/issues/questions/{self.question['id']}/conversation",
                                        json={"conversation_id": opened["conversation_id"],
                                              "provider": "codex", "text": "Why?"})
        self.assertEqual(409, response.status_code)
        self.assertEqual("unavailable", response.json()["state"])
        answer.assert_not_called()
        paid.assert_not_called()

    def test_admin_gate_protects_every_pilot_endpoint(self):
        routes._state["require_admin"] = lambda request: (_ for _ in ()).throw(Exception("owner only"))
        with self.assertRaises(Exception):
            self.client.post(f"/apps/issues/questions/{self.question['id']}/conversation/open")


if __name__ == "__main__":
    unittest.main()
