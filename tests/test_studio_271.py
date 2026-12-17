"""Studio #271: Antigravity is an authenticated Google agent, never an alias for Claude."""

import tempfile
import unittest
from pathlib import Path

from core.connector.identity import LABELS, PROVIDERS, acting_role, attributed_role
from core.connector.tools import ToolError, connector_app
from core.coordination.pr_reviews import PRReviews
from core.coordination.store import ROLES, Refused
from core.memory.store import SOURCES as MEMORY_SOURCES
from core.memory.updates import SOURCES as UPDATE_SOURCES
from database import Database, reset_current_user_id, set_current_user_id

SHA = "a" * 40
SHA2 = "b" * 40


class Studio271IdentityTests(unittest.TestCase):
    def test_studio_271_antigravity_resolves_only_to_google_gemini(self):
        token = connector_app.set("Antigravity")
        try:
            self.assertEqual(acting_role({}), "gemini")
            self.assertEqual(attributed_role({}, name="source"), "gemini")
            self.assertEqual(PROVIDERS["gemini"], "google")
            self.assertEqual(LABELS["gemini"], "Antigravity (Gemini)")
            with self.assertRaises(ToolError):
                acting_role({"role": "claude"})
            with self.assertRaises(ToolError):
                attributed_role({"assistant": "chatgpt"})
        finally:
            connector_app.reset(token)

    def test_studio_271_unknown_client_cannot_claim_gemini(self):
        token = connector_app.set("Unknown")
        try:
            with self.assertRaises(ToolError):
                acting_role({"role": "gemini"})
        finally:
            connector_app.reset(token)

    def test_studio_271_coordination_and_attribution_accept_gemini(self):
        self.assertIn("gemini", ROLES)
        self.assertEqual(MEMORY_SOURCES["gemini"], "Antigravity (Gemini)")
        self.assertEqual(UPDATE_SOURCES["gemini"], "Antigravity (Gemini)")


class Studio271ReviewBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "reviews.db"))
        self.db.init()
        conn = self.db.connect()
        conn.execute("INSERT INTO users (email, display_name, password_hash, role) "
                     "VALUES ('admin@example.test', 'Admin', 'test', 'admin')")
        conn.execute("INSERT INTO app_feedback_reports (title, raw_feedback, user_id) "
                     "VALUES ('Synthetic', 'Test', 1)")
        self.report = conn.execute("SELECT max(id) FROM app_feedback_reports").fetchone()[0]
        conn.execute("CREATE TABLE IF NOT EXISTS dieter_chat_builds (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "pull_request INTEGER, builder_lane TEXT DEFAULT '', report_id INTEGER)")
        conn.execute("INSERT INTO dieter_chat_builds (pull_request, builder_lane, report_id) "
                     "VALUES (700, 'codex', ?)", (self.report,))
        self.db._commit()
        self.user_token = set_current_user_id(1)
        self.reviews = PRReviews(self.db, clock=lambda: 10000.0)

    def tearDown(self):
        reset_current_user_id(self.user_token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_271_google_reviews_openai_exact_head_only(self):
        self.reviews.check(700, SHA, "high")
        queued = next(item for item in self.reviews.queue() if item["pr"] == 700)
        self.assertIn("gemini", queued["may_review"])
        saved = self.reviews.submit(700, SHA, "gemini", "pass", ["diff", "tests"], "Boundary is sound.")
        self.assertEqual((saved["reviewer_role"], saved["reviewer_provider"]), ("gemini", "google"))
        self.assertTrue(self.reviews.check(700, SHA, "high")["ok"])
        self.assertFalse(self.reviews.check(700, SHA2, "high")["ok"])

    def test_studio_271_google_cannot_review_google_builder(self):
        self.reviews.check(702, SHA, "high")
        self.reviews.register_builder(702, SHA, "gemini", "antigravity", self.report, "google")
        queued = next(item for item in self.reviews.queue() if item["pr"] == 702)
        self.assertNotIn("gemini", queued["may_review"])
        with self.assertRaises(Refused):
            self.reviews.submit(702, SHA, "gemini", "pass", ["diff"], "Same provider.")
