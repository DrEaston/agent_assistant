import tempfile
import unittest
from pathlib import Path

from apps.kitchen import onboarding, pages
from database import Database


class Studio257KitchenPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "kitchen-consent.db"))
        self.db.init()
        self.user_id = self.db.create_user("tester@example.com", "Tester", "x", "user")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_257_consent_is_required_once_and_versions_are_stored(self):
        consent = onboarding.Consent(self.db)
        consent.ensure_invited(self.user_id)
        self.assertFalse(consent.accepted_current(self.user_id))
        with self.assertRaisesRegex(ValueError, "Accept both"):
            consent.accept(self.user_id, True, False)
        accepted = consent.accept(self.user_id, True, True)
        self.assertTrue(consent.accepted_current(self.user_id))
        self.assertEqual(accepted["privacy_version"], onboarding.PRIVACY_VERSION)
        self.assertEqual(accepted["terms_version"], onboarding.TERMS_VERSION)
        self.assertTrue(accepted["privacy_accepted_at"])
        self.assertTrue(accepted["terms_accepted_at"])

    def test_studio_257_signed_out_pages_state_storage_ai_and_deletion_request(self):
        privacy = pages.privacy_page("privacy@example.com").body.decode()
        terms = pages.terms_page("privacy@example.com").body.decode()
        for text in ("recipes", "recipe photos", "shopping lists", "meal plans", "Ask Dieter",
                     "Anthropic (Claude)", "recipe chat and recipe-edit tools", "OpenAI",
                     "Nothing is deleted automatically"):
            self.assertIn(text, privacy)
        self.assertIn("free, invite-only test", terms)
        self.assertIn("food-safety advice", terms)
        self.assertIn("privacy@example.com", privacy)
