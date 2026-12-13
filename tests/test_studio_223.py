"""Main is tested before deploy, and a failure alerts Curtis and the agents (Studio #223)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.chat import routes
from core.notify import routes as notify_routes
from database import Database

ROOT = Path(__file__).resolve().parents[1]


class Studio223MainDeployGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "gate.db"))
        self.db.init()
        self.db.connect().execute(
            "INSERT INTO users (email, display_name, password_hash, role) "
            "VALUES ('admin@example.test', 'Admin', 'test', 'admin')")
        self.db._commit()
        self.old_setup = dict(routes._setup)
        self.old_notify = dict(notify_routes._state)
        routes.configure(self.db, lambda request: None)
        notify_routes.configure(self.db)
        notify_routes.store().after_post = lambda: None
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.env = mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": "secret"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        routes._setup.clear()
        routes._setup.update(self.old_setup)
        notify_routes._state.clear()
        notify_routes._state.update(self.old_notify)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_223_deploy_waits_for_main_tests(self):
        workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("tests:\n    uses: ./.github/workflows/ci.yml", workflow)
        self.assertIn("deploy:\n    needs: tests", workflow)
        self.assertIn("report-test-failure:\n    needs: tests\n    if: failure()", workflow)

    def test_studio_223_failure_push_and_agent_escalation_are_deduplicated(self):
        body = {"sha": "a" * 40, "run_id": "123", "merges": ["abc First merge", "def Second merge"]}
        for _ in range(2):
            response = self.client.post("/chat/api/main-test-failure", json=body,
                                        headers={"X-Dieter-Build": "secret"})
            self.assertEqual(response.status_code, 200)
        conn = self.db.connect()
        notification = conn.execute("SELECT * FROM dieter_notifications").fetchall()
        messages = conn.execute("SELECT * FROM coord_messages").fetchall()
        self.assertEqual((len(notification), len(messages)), (1, 1))
        self.assertEqual(notification[0]["push"], 1)
        self.assertIn("First merge", notification[0]["body"])
        self.assertEqual(messages[0]["recipient_role"], "all")
        self.assertEqual(messages[0]["severity"], "urgent")

    def test_studio_223_failure_endpoint_requires_build_token(self):
        response = self.client.post("/chat/api/main-test-failure", json={"sha": "a", "run_id": "1"})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
