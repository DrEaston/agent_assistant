"""Studio #324: the product site exists only as an isolated, noindexed preview."""

import unittest
import warnings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from apps.public_site import routes


class PublicSitePreviewTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        app.include_router(routes.published_router)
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
        self.assertIn("Sign up for Kitchen", kitchen)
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

    def test_deeter_host_routes_signed_out_product_pages_only(self):
        expected = {
            "/": routes.PUBLISHED_PREFIX + "/",
            "/kitchen": routes.PUBLISHED_PREFIX + "/kitchen",
            "/trainer": routes.PUBLISHED_PREFIX + "/trainer",
            "/studio": routes.PUBLISHED_PREFIX + "/studio",
            "/privacy": routes.PUBLISHED_PREFIX + "/privacy",
        }
        for path, target in expected.items():
            self.assertEqual(routes.published_target("deeter.ai", path), target)
            self.assertEqual(routes.published_target("www.deeter.ai:443", path), target)
            self.assertIsNone(routes.published_target("askdieter.ai", path))
            self.assertIsNone(routes.published_target("deeter.ai", path, authenticated=True))
        self.assertIsNone(routes.published_target("deeter.ai", "/mcp"))
        self.assertIsNone(routes.published_target("deeter.ai", "/oauth/authorize"))
        self.assertIsNone(routes.published_target("deeter.ai", "/trainer", method="POST"))

    def test_published_pages_are_linked_and_indexable(self):
        for page in ("home", "kitchen", "trainer", "studio", "privacy"):
            path = "/" if page == "home" else f"/{page}"
            response = self.client.get(routes.PUBLISHED_PREFIX + path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("x-robots-tag", response.headers)
            self.assertNotIn('name="robots"', response.text)
            self.assertNotIn("Unpublished preview", response.text)
            for product in ("kitchen", "trainer", "studio"):
                self.assertIn(f'href="/{product}"', response.text)

    def test_home_branding_uses_original_gradient_and_privacy_is_public(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn("Built from the real products", home)
        self.assertIn('href="/privacy">Privacy</a>', home)
        self.assertIn('<main class="landing landing-home">', home)
        css_path = routes.Path(__file__).parents[1] / "core" / "ui" / "static" / "dieter.css"
        css = css_path.read_text()
        kicker_rule = css.split(".landing-home .landing-hero .landing-kicker", 1)[1].split("}", 1)[0]
        self.assertIn("linear-gradient(90deg, var(--heat-0), var(--heat-4), var(--heat-8))", kicker_rule)
        self.assertIn("-webkit-background-clip: text", kicker_rule)
        self.assertIn("background-clip: text", kicker_rule)
        self.assertIn("color: transparent", kicker_rule)

        kitchen = self.client.get(routes.PUBLISHED_PREFIX + "/kitchen").text
        self.assertIn('<main class="landing">', kitchen)

        privacy = self.client.get(routes.PUBLISHED_PREFIX + "/privacy")
        self.assertEqual(privacy.status_code, 200)
        self.assertIn("The public site", privacy.text)
        self.assertIn('href="/kitchen/privacy"', privacy.text)
        self.assertIn('href="/trainer/privacy"', privacy.text)
        self.assertIn("access, correction, export, or deletion", privacy.text)

    def test_home_has_accessible_synthetic_product_demos(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertEqual(home.count('<article class="product-demo '), 3)
        self.assertIn("Illustrative samples built in the products' real interface styles.", home)
        self.assertIn('aria-label="Synthetic running route with six detected stride segments highlighted"', home)
        self.assertIn('aria-label="Illustrative six-hour workflow timeline for five AI worker lanes"', home)
        self.assertIn("Your life, connected.", home)
        self.assertIn("A shared memory you control", home)
        self.assertNotIn("Curtis", home)
        for product in ("Kitchen", "Studio", "Trainer"):
            self.assertIn(f"Explore {product}", home)

    def test_home_uses_labeled_sample_components_instead_of_raw_screenshots(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn("public-site/trainer-run-cropped.png", home)
        self.assertNotIn("public-site/studio-cropped.png", home)
        self.assertIn("Illustrative workout · sample data", home)
        self.assertIn("Illustrative workflow · sample statuses", home)
        self.assertIn('<div class="trainer-demo-grid">', home)
        self.assertIn('<div class="studio-sample">', home)

    def test_home_product_demos_start_collapsed_with_visible_links(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertEqual(3, home.count('<details class="product-demo-details">'))
        self.assertNotIn('<details class="product-demo-details" open', home)
        approved_visible_copy = (
            "Connected context",
            "Deeter keeps your data in one place, so connected AI assistants can pick up where you left off through MCP.",
            "Share recipes, make them your own, and cook together.",
            "Pass along a recipe, save an adapted copy, exchange cooking notes, and turn the week into one shopping list.",
            "Understand every interval and the big picture.",
            "Break down pace, splits, and strides, then follow how your training develops over time.",
            "Turn ideas into working software across AI agents.",
        )
        for copy in approved_visible_copy:
            self.assertIn(copy, home)
        self.assertNotIn("<strong>Trainer:</strong>", home)
        self.assertNotIn("<strong>Kitchen:</strong>", home)
        self.assertNotIn("Plan a week of meals", home)
        self.assertNotIn("Want to build something of your own?", home)
        for product in ("Kitchen", "Trainer", "Studio"):
            self.assertIn(f"Open {product} sample", home)
            self.assertIn(f"Close {product} sample", home)
            link = f'href="/{product.lower()}">Explore {product}'
            self.assertIn(link, home)
            self.assertLess(home.index(link), home.index(f"Open {product} sample"))

    def test_home_copy_does_not_repeat_see_openings(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn(">See how", home)
        self.assertNotIn(". See ", home)

    def test_home_trainer_demo_uses_one_consistent_stride_workout(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        demo = routes.TRAINER_DEMO
        self.assertIn(demo["title"], home)
        self.assertIn("See all 6 strides", home)
        self.assertIn("Duration · distance · pace", home)
        self.assertIn('aria-label="Synthetic running route with six detected stride segments highlighted"', home)
        self.assertEqual(6, home.count('class="demo-route-stride"'))
        for stride in demo["strides"]:
            with self.subTest(stride=stride["number"]):
                expected_pace_seconds = round(stride["seconds"] / stride["miles"])
                self.assertEqual(
                    f"{expected_pace_seconds // 60}:{expected_pace_seconds % 60:02d}/mi",
                    stride["pace"],
                )
                self.assertEqual(2, home.count(f'data-stride="{stride["number"]}"'))
                for value in (stride["duration"], stride["distance"], stride["pace"]):
                    self.assertIn(value, home)

    def test_product_pages_use_approved_positioning(self):
        studio = self.client.get(routes.PUBLISHED_PREFIX + "/studio").text
        self.assertIn("Keep AI on track", studio)
        self.assertIn("records each request", studio)
        self.assertIn("private pilot in development", studio)

    def test_live_app_dispatches_only_the_new_host_to_the_public_home(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        client = TestClient(api.app, follow_redirects=False)
        published = client.get("/", headers={"host": "deeter.ai"})
        legacy = client.get("/", headers={"host": "askdieter.ai"})
        self.assertEqual(published.status_code, 200)
        self.assertIn("Meet the Deeter products", published.text)
        self.assertEqual(legacy.status_code, 303)
        self.assertIn(legacy.headers["location"], {"/register", "/trainer"})


if __name__ == "__main__":
    unittest.main()
