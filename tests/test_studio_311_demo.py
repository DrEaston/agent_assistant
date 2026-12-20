"""Studio #311 phase 1: local synthetic profile and workspace isolation."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from apps.studio_demo import create_app
from apps.studio_demo.adapters import ExternalActionDisabled, RecordingAdapters
from apps.studio_demo.store import DemoStore, seed
from apps.studio_demo.policy import WorkspaceContext


class StandaloneStudioDemoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "studio-demo.db"
        seed(self.path)
        self.app = create_app(self.path, workspace_id=1)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_route_allowlist_excludes_household_and_operational_endpoints(self):
        paths = {route.path for route in self.app.routes}
        self.assertEqual(paths, {
            "/assets", "/health", "/", "/now", "/reports/{report_id}", "/questions", "/history"
        })
        for forbidden in ("kitchen", "trainer", "assistant", "memory", "connector", "merge", "deploy", "notify"):
            self.assertFalse(any(forbidden in path for path in paths), (forbidden, paths))

    def test_demo_starts_without_secrets_and_shows_real_queue_review_shapes(self):
        self.assertEqual(self.client.get("/health").json(), {
            "status": "ok", "profile": "studio-demo", "external_actions": "disabled"
        })
        now = self.client.get("/now")
        self.assertEqual(now.status_code, 200)
        for text in ("Building", "Queued", "Needs review", "Waiting for the active lane", "$0.00"):
            self.assertIn(text, now.text)
        detail = self.client.get("/reports/101")
        for text in ("Approvals", "Merge", "disabled in demo", "History", "synthetic-local-runner"):
            self.assertIn(text, detail.text)

    def test_empty_database_has_local_onboarding_and_no_auto_seed(self):
        empty = Path(self.tmp.name) / "empty.db"
        client = TestClient(create_app(empty, workspace_id=1))
        page = client.get("/", follow_redirects=False)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Start with an isolated workspace", page.text)

    def test_other_workspace_cannot_enumerate_or_fetch_any_scoped_resource(self):
        store = DemoStore(self.path, WorkspaceContext("sample-owner", 1))
        serialized = repr({"reports": store.reports(), "questions": store.questions(),
                           "claims": store.claims(), "audit": store.audit(), "metrics": store.metrics()})
        for private in ("Private fixture", "private question", "private.event", "private-runner"):
            self.assertNotIn(private, serialized)
        self.assertIsNone(store.report(201))
        self.assertEqual(self.client.get("/reports/201").status_code, 404)
        report = store.report(101)
        self.assertEqual([item["label"] for item in report["approvals"]],
                         ["Create draft change", "Merge", "Deploy"])
        self.assertEqual(len(report["history"]), 2)
        self.assertEqual(len(report["jobs"]), 1)

    def test_every_external_adapter_fails_closed_and_only_records_attempt(self):
        adapters = RecordingAdapters()
        for capability in ("repository", "provider", "notify", "merge", "deploy", "spend"):
            with self.assertRaises(ExternalActionDisabled):
                getattr(adapters, capability)("synthetic attempt")
        self.assertEqual(len(adapters.events), 6)


if __name__ == "__main__":
    unittest.main()
