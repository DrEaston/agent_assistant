"""Studio #324: the product site exists only as an isolated, noindexed preview."""

from html import unescape
from io import BytesIO
import unittest
import warnings
from xml.etree import ElementTree as ET

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from apps.public_site import routes
from core import ui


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
            self.assertNotIn('property="og:image"', response.text)
            self.assertNotIn('name="twitter:image"', response.text)

    def test_calls_to_action_describe_current_access(self):
        kitchen = self.client.get(routes.PREFIX + "/kitchen").text
        trainer = self.client.get(routes.PREFIX + "/trainer").text
        studio = self.client.get(routes.PREFIX + "/studio").text
        self.assertIn('href="/kitchen/signup"', kitchen)
        self.assertIn("Sign up for Kitchen", kitchen)
        self.assertIn("No approval wait", kitchen)
        self.assertIn("data-kitchen-demo", kitchen)
        self.assertIn('data-demo-serves="4"', kitchen)
        self.assertIn('href="/trainer/signup"', trainer)
        self.assertIn("Sign up for Trainer", trainer)
        self.assertIn("Connect COROS", trainer)
        self.assertNotIn("Connect Strava", trainer)
        self.assertIn("trainer-demo-grid", trainer)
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

    def test_published_pages_share_the_versioned_large_card(self):
        url = "https://deeter.ai" + ui.asset_url("public-site/og-deeter.png")
        self.assertRegex(url, r"^https://deeter\.ai/static/ui/public-site/og-deeter\.png\?v=[a-f0-9]+$")
        for path, page in routes.PUBLIC_PATHS.items():
            with self.subTest(path=path):
                html = unescape(self.client.get(routes.PUBLISHED_PREFIX + path).text)
                self.assertIn(f'<meta property="og:image" content="{url}">', html)
                self.assertIn('<meta property="og:image:type" content="image/png">', html)
                self.assertIn('<meta property="og:image:width" content="1200">', html)
                self.assertIn('<meta property="og:image:height" content="630">', html)
                self.assertIn('<meta name="twitter:card" content="summary_large_image">', html)
                self.assertIn(f'<meta name="twitter:image" content="{url}">', html)
                content = routes.PAGES[page]
                self.assertIn(f'<meta name="twitter:title" content="{content["title"]} · Deeter">', html)
                self.assertIn(f'<meta name="twitter:description" content="{content["description"]}">', html)
                self.assertIn('property="og:image:alt" content="Deeter — It\'s all in the deets.', html)
                self.assertIn('name="twitter:image:alt" content="Deeter — It\'s all in the deets.', html)

    def test_public_site_serves_social_png_and_uses_trainer_pace_palette(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        client = TestClient(api.app, base_url="https://deeter.ai", follow_redirects=False)
        card = client.get(ui.asset_url("public-site/og-deeter.png"))
        self.assertEqual(card.status_code, 200)
        self.assertEqual(card.headers["content-type"], "image/png")
        with Image.open(BytesIO(card.content)) as image:
            image.load()
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", (1200, 630)))

        url = ui.asset_url("public-site/trainer-route.svg")
        for path in ("/", "/trainer"):
            self.assertIn(f'src="{url}"', client.get(path).text)
        svg = ET.fromstring(client.get(url).content)
        self.assertEqual(svg.get("viewBox"), "0 0 480 360")
        strokes = [p.get("stroke") for p in svg.iterfind(".//{*}path")]
        self.assertEqual(strokes[1:], [
            "#00aeef", "#3b83d6", "#7657be", "#b12ca5", "#ec008c",
            "#f13d69", "#f67946", "#fab623", "#fff200",
        ])

    def test_home_branding_uses_two_color_gradient_and_privacy_is_public(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn("Built from the real products", home)
        self.assertIn('href="/privacy">Privacy</a>', home)
        self.assertIn('<main class="landing landing-home"', home)
        css_path = routes.Path(__file__).parents[1] / "core" / "ui" / "static" / "dieter.css"
        css = css_path.read_text()
        self.assertIn('class="landing-brand"', home)
        self.assertIn("--wordmark: linear-gradient(90deg, var(--brand-indigo), var(--brand-purple))", css)
        dark = css.split("--wordmark-dark:", 1)[1].split(";", 1)[0]
        self.assertEqual(dark.count("color-mix("), 2)
        for token in ("--brand-indigo", "--brand-purple"):
            self.assertIn(token, dark)
        landing = css.split(".landing {", 1)[1].split("}", 1)[0]
        self.assertIn("--wordmark: var(--wordmark-dark)", landing)
        # Studio #418: restrained indigo/purple/blue ambient glow over obsidian, no neon.
        self.assertIn("radial-gradient", landing)
        self.assertIn("#090c11", landing)
        for token in ("--brand-indigo", "--brand-purple", "--brand-blue"):
            self.assertIn(token, landing)
        brand = css.split(".landing .landing-brand,", 1)[1].split("}", 1)[0]
        self.assertIn(".landing-home .landing-hero .landing-kicker", brand)
        self.assertIn("background: var(--wordmark)", brand)
        self.assertIn("background-clip: text", brand)
        rule = css.split(".primary {", 1)[1].split("}", 1)[0]
        self.assertIn("background: var(--brand-blue)", rule)
        self.assertIn("color: white", rule)
        rule = css.split(".landing .landing-cta {", 1)[1].split("}", 1)[0]
        self.assertIn("linear-gradient(135deg, var(--brand-indigo), var(--brand-purple))", rule)
        self.assertIn("color: white", rule)
        # Product titles take their card's accent, not the blue link colour (Studio #418).
        self.assertNotIn("var(--text,", css)
        name = css.split(".landing-product-name {", 1)[1].split("}", 1)[0]
        self.assertIn("var(--card-accent", name)
        self.assertIn('.landing-product-link[href="#product-kitchen"], .product-demo-kitchen { --card-accent: var(--brand-orange); }', css)
        self.assertNotIn("#4ade80", css)

        kitchen = self.client.get(routes.PUBLISHED_PREFIX + "/kitchen").text
        self.assertIn('<main class="landing landing-page-kitchen">', kitchen)

        privacy = self.client.get(routes.PUBLISHED_PREFIX + "/privacy")
        self.assertEqual(privacy.status_code, 200)
        self.assertIn("The public site", privacy.text)
        self.assertIn('href="/kitchen/privacy"', privacy.text)
        self.assertIn('href="/trainer/privacy"', privacy.text)
        self.assertIn("access, correction, export, or deletion", privacy.text)

    def test_explore_pages_have_product_accents_and_studio_demo(self):
        for page in ("trainer", "kitchen", "studio"):
            with self.subTest(page=page):
                html = self.client.get(routes.PUBLISHED_PREFIX + "/" + page).text
                self.assertIn(f"landing-page-{page}", html)
        studio = self.client.get(routes.PUBLISHED_PREFIX + "/studio").text
        self.assertIn("data-studio-demo", studio)
        self.assertIn("data-demo-range", studio)
        trainer = self.client.get(routes.PUBLISHED_PREFIX + "/trainer").text
        self.assertIn("trainer-route.svg", trainer)
        self.assertNotIn("trainer-route-real.png", trainer)

    def test_home_has_accessible_synthetic_product_demos(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertEqual(home.count('<article class="product-demo '), 3)
        self.assertIn("Meet the Deeter products", home)
        self.assertIn('class="landing-nav"', home)
        self.assertNotIn('class="landing-pillars"', home)
        self.assertIn("landing-hero-memory", home)
        self.assertIn("/static/ui/public-site/trainer-route.svg", home)
        self.assertIn('aria-label="Illustrative six-hour workflow timeline for five AI worker lanes"', home)
        self.assertIn("<h1>It's all in the deets.</h1>", unescape(home))
        self.assertNotIn("<h1>Your life, connected.</h1>", home)
        self.assertIn("A shared memory you actually control", home)
        self.assertNotIn("Curtis", home)
        for product in ("Kitchen", "Studio", "Trainer"):
            self.assertIn(f"Explore {product}", home)

    def test_home_uses_labeled_sample_components_instead_of_raw_screenshots(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn("public-site/trainer-run-cropped.png", home)
        self.assertNotIn("public-site/studio-cropped.png", home)
        self.assertIn("/static/ui/public-site/trainer-route.svg", home)
        self.assertIn("40 mi goal", home)
        self.assertIn("Interactive sample · real GPS route &amp; pace telemetry", home)
        self.assertIn("Interactive sample · tap a range chip to inspect lanes", home)
        self.assertIn('<div class="trainer-demo-grid">', home)
        self.assertIn('<div class="studio-sample" data-studio-demo>', home)
        self.assertIn('data-demo-serves="2"', home)
        self.assertIn('data-demo-serves="4"', home)

    def test_home_product_cards_are_individual_visual_blocks(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        for name in ("trainer", "kitchen", "studio"):
            self.assertIn('id="product-%s" data-visual-block="card-%s"' % (name, name), home)
            self.assertIn("Jump to %s" % name.title(), home)
        self.assertNotIn("Explore the demos", home)

    def test_home_product_links_jump_to_cards_before_pillars(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        for name in ("trainer", "kitchen", "studio"):
            self.assertEqual(1, home.count('href="#product-%s"' % name))
            self.assertEqual(1, home.count('id="product-%s"' % name))
        self.assertLess(home.index('href="#product-trainer"'), home.index("landing-hero-memory"))
        self.assertLess(home.index("landing-hero-memory"), home.index('id="product-trainer"'))

    def test_home_has_no_status_badges_and_one_theme(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        for gone in ("Open now", "Private pilot", "Real actions, zero guesswork", "Private by default"):
            self.assertNotIn(gone, home)
        self.assertEqual(1, home.count('class="landing-hero-memory"'))

    def test_home_product_demos_start_collapsed_with_visible_links(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertEqual(3, home.count('<details class="product-demo-details">'))
        self.assertNotIn('<details class="product-demo-details" open', home)
        for copy in (
            "One shared memory",
            "See the speed hiding inside every mile.",
            "Recipes you actually cook. Groceries in one tap.",
            "Turn messy ideas into shipped software — without babysitting AI.",
        ):
            self.assertIn(copy, home)
        for product in ("Kitchen", "Trainer", "Studio"):
            self.assertIn(f"Open interactive {product} demo", home)
            self.assertIn(f"Hide {product} demo", home)
            link = f'href="/{product.lower()}">Explore {product}'
            self.assertIn(link, home)
            self.assertLess(home.index(link), home.index(f"Open interactive {product} demo"))

    def test_home_copy_is_clean_and_distinct(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        self.assertNotIn(">See how", home)
        self.assertNotIn(". See ", home)

    def test_home_trainer_demo_uses_one_consistent_stride_workout(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        demo = routes.TRAINER_DEMO
        self.assertIn(demo["title"], home)
        self.assertIn(f"See all {len(demo['strides'])} detected strides", home)
        self.assertIn("Duration · distance · pace", home)
        self.assertIn(ui.asset_url(demo["route_image"]), home)
        self.assertIn("40 mi goal", home)
        self.assertEqual(7, len(demo["strides"]))
        for stride in demo["strides"]:
            with self.subTest(stride=stride["number"]):
                expected_pace_seconds = round(stride["seconds"] / stride["miles"])
                self.assertEqual(
                    f"{expected_pace_seconds // 60}:{expected_pace_seconds % 60:02d}/mi",
                    stride["pace"],
                )
                self.assertEqual(1, home.count(f'data-stride="{stride["number"]}"'))
                for value in (stride["duration"], stride["distance"], stride["pace"]):
                    self.assertIn(value, home)

    def test_product_pages_use_approved_positioning(self):
        studio = self.client.get(routes.PUBLISHED_PREFIX + "/studio").text
        self.assertIn("Parallel agent lanes", studio)
        self.assertIn("Capture every idea", studio)
        self.assertIn("private pilot in development", studio)

    def test_live_app_dispatches_only_the_new_host_to_the_public_home(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        client = TestClient(api.app, follow_redirects=False)
        published = client.get("/", headers={"host": "deeter.ai"})
        www_redirect = client.get("/kitchen?ref=test", headers={"host": "www.deeter.ai"})
        self.assertEqual(www_redirect.status_code, 301)
        self.assertEqual(www_redirect.headers["location"], "https://deeter.ai/kitchen?ref=test")
        legacy = client.get("/", headers={"host": "askdieter.ai"})
        self.assertEqual(published.status_code, 200)
        self.assertIn("Meet the Deeter products", published.text)
        self.assertNotIn("x-robots-tag", published.headers)
        self.assertIn('<link rel="canonical" href="https://deeter.ai/">', published.text)
        self.assertIn('<meta name="description"', published.text)
        self.assertIn('<meta property="og:title"', published.text)
        self.assertEqual(legacy.status_code, 303)
        self.assertIn(legacy.headers["location"], {"/register", "/trainer"})

        robots_deeter = client.get("/robots.txt", headers={"host": "deeter.ai"})
        self.assertEqual(robots_deeter.status_code, 200)
        self.assertIn("Sitemap: https://deeter.ai/sitemap.xml", robots_deeter.text)
        self.assertIn("Disallow: /login", robots_deeter.text)

        robots_legacy = client.get("/robots.txt", headers={"host": "askdieter.ai"})
        self.assertEqual(robots_legacy.status_code, 200)
        self.assertIn("Disallow: /", robots_legacy.text)
        self.assertNotIn("Sitemap:", robots_legacy.text)

        sitemap = client.get("/sitemap.xml", headers={"host": "deeter.ai"})
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn("application/xml", sitemap.headers["content-type"])
        for path in ("/", "/kitchen", "/trainer", "/studio", "/privacy"):
            self.assertIn(f"<loc>https://deeter.ai{path}</loc>", sitemap.text)

        login = client.get("/login", headers={"host": "deeter.ai"})
        self.assertEqual(login.status_code, 200)
        self.assertEqual("noindex, nofollow", login.headers.get("x-robots-tag"))


if __name__ == "__main__":
    unittest.main()
