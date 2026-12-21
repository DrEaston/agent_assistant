"""Studio #324: the product site exists only as an isolated, noindexed preview."""

import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from apps.public_site import routes


class PublicSitePreviewTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def test_mount_requires_explicit_synthetic_preview(self):
        self.assertFalse(routes.enabled(False, {}))
        self.assertFalse(routes.enabled(True, {}))
        self.assertTrue(routes.enabled(True, {"PUBLIC_SITE_PREVIEW": "true"}))
        with self.assertRaisesRegex(RuntimeError, "validated synthetic preview"):
            routes.enabled(False, {"PUBLIC_SITE_PREVIEW": "1"})

    def test_all_four_pages_are_linked_and_noindexed(self):
        for path in ("/", "/kitchen", "/trainer", "/studio"):
            response = self.client.get(routes.PREFIX + path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["x-robots-tag"], routes.NOINDEX)
            self.assertIn(f'<meta name="robots" content="{routes.NOINDEX}">', response.text)
            for product in ("kitchen", "trainer", "studio"):
                self.assertIn(f'href="{routes.PREFIX}/{product}"', response.text)
            self.assertIn("Unpublished preview", response.text)

    def test_calls_to_action_describe_current_access(self):
        kitchen = self.client.get(routes.PREFIX + "/kitchen").text
        trainer = self.client.get(routes.PREFIX + "/trainer").text
        studio = self.client.get(routes.PREFIX + "/studio").text
        self.assertIn('href="/kitchen/signup"', kitchen)
        self.assertIn('href="/login?next=/apps/trainer"', trainer)
        self.assertIn("invitation-only", trainer)
        self.assertIn("private pilot in development", studio)
        self.assertNotIn('href="/apps/issues"', studio)

    def test_pages_contain_no_representative_private_fixture_content(self):
        for page in ("home", "kitchen", "trainer", "studio"):
            path = "/" if page == "home" else f"/{page}"
            body = self.client.get(routes.PREFIX + path).text
            for marker in ("EEG headband", "Calcium imaging analysis", "Recipe display app"):
                self.assertNotIn(marker, body)

    def test_unknown_product_is_not_exposed(self):
        self.assertEqual(self.client.get(routes.PREFIX + "/unknown").status_code, 404)


if __name__ == "__main__":
    unittest.main()
