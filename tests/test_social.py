import tempfile
import unittest
from pathlib import Path

from apps.social.store import SocialStore
from core.sourced_drafts import Claim, DraftValidationError, validate_claims
from database import Database


class SocialStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "social.db"))
        self.db.init()
        self.store = SocialStore(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_studio_237_manual_week_has_two_independent_sourced_drafts(self):
        drafts = self.store.create_fixture_week(1, "2026-12-14")
        self.assertEqual({"running", "milestone"}, {draft["kind"] for draft in drafts})
        self.assertTrue(all(draft["claims"][0]["source_url"].startswith("/") for draft in drafts))
        self.assertEqual(2, len(self.store.create_fixture_week(1, "2026-12-14")))
        self.assertEqual(2, len(self.store.queue(1)))

    def test_studio_237_edits_and_review_transitions_are_durable(self):
        draft = self.store.create_fixture_week(1, "2026-12-14")[0]
        draft = self.store.edit(1, draft["id"], "Current reviewed caption")
        self.assertEqual("editing", draft["status"])
        self.assertEqual("approved", self.store.transition(1, draft["id"], "approve")["status"])
        copied = self.store.transition(1, draft["id"], "copy")
        self.assertEqual("Current reviewed caption", copied["caption"])
        rejected = self.store.transition(1, draft["id"], "reject")
        with self.assertRaises(DraftValidationError):
            self.store.transition(1, rejected["id"], "approve")
        self.assertEqual("editing", self.store.transition(1, rejected["id"], "edit")["status"])

    def test_studio_237_rejects_restricted_external_or_unsourced_claims(self):
        bad = (
            Claim("A Strava result", "strava", "/apps/trainer", "Workout"),
            Claim("An external claim", "project", "https://example.com", "Website"),
        )
        for claim in bad:
            with self.subTest(claim=claim):
                with self.assertRaises(DraftValidationError):
                    validate_claims([claim])
        with self.assertRaises(DraftValidationError):
            validate_claims([])


if __name__ == "__main__":
    unittest.main()
