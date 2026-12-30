import unittest
from pathlib import Path

from apps.academy.manifest import APP as ACADEMY_APP
from apps.issues.store import StudioStore
from apps.pipeline import pipeline_for_area, studio_area_options
from core import ui
from core.ui import NAV_APPS, nav_apps, reset_visible_apps, set_visible_apps


class TestAcademyTopLevelPlacement(unittest.TestCase):
    def test_nav_apps_includes_academy_and_pilot_scope_hides_it(self):
        self.assertIn(("academy", "Academy", "/academy"), NAV_APPS)
        self.assertIn(("academy", "Academy", "/academy"), nav_apps())

        token = set_visible_apps({"kitchen"})
        try:
            self.assertEqual((("kitchen", "Kitchen", "/apps/recipes"),), nav_apps())
        finally:
            reset_visible_apps(token)

        token = set_visible_apps({"trainer"})
        try:
            self.assertEqual((("trainer", "Trainer", "/apps/trainer"),), nav_apps())
        finally:
            reset_visible_apps(token)

    def test_today_template_renders_academy_tile_with_and_without_lessons(self):
        env = ui.templates(Path("apps/launcher/templates"))
        tpl = env.get_template("today.html")
        base_ctx = {
            "today_label": "Tuesday, Dec 29",
            "greeting": "Good evening",
            "first_name": "Curtis",
            "for_you": [],
            "training": None,
            "workout": None,
            "morning": None,
            "thanksgiving": None,
            "planned_meals": [],
            "shopping": None,
            "focus": None,
            "playlist_drafts": 0,
        }

        empty_html = tpl.render(**base_ctx, personal={"learning": [], "projects": []})
        self.assertIn('class="tile accent-academy" href="/academy"', empty_html)
        self.assertIn("Explore learning campaigns", empty_html)

        lesson_html = tpl.render(
            **base_ctx,
            personal={
                "learning": [
                    {
                        "title": "Contain SSRF blast radius",
                        "campaign": "Security",
                        "url": "/academy/2/chapter/7",
                        "mastery": 2,
                        "target": 3,
                        "xp": 40,
                    }
                ],
                "projects": [],
            },
        )
        self.assertIn('class="tile accent-academy" href="/academy"', lesson_html)
        self.assertIn("Contain SSRF blast radius", lesson_html)
        self.assertIn("Security · Mastery 2/3", lesson_html)

    def test_dieter_css_has_accent_academy_dark_and_light(self):
        css = (Path("core/ui/static/dieter.css")).read_text(encoding="utf-8")
        self.assertIn(".accent-academy {", css)
        self.assertIn(':root[data-theme="light"] .accent-academy {', css)

    def test_academy_manifest_pipeline_and_studio_routing(self):
        self.assertEqual("Academy", ACADEMY_APP["issue_area"])
        self.assertIn("Academy", studio_area_options())
        pipeline = pipeline_for_area("Academy")
        self.assertIsNotNone(pipeline)
        self.assertEqual("Academy", pipeline.area)
        self.assertIn("apps/academy/", pipeline.owned_paths)

        item = StudioStore._morning_item({"area": "Academy", "report_title": "Academy update", "report_id": 440})
        self.assertEqual("Academy", item["group"])
        self.assertEqual("/academy", item["live_url"])

        import api

        self.assertEqual("Academy", api.app_area_from_url("/academy"))
        self.assertEqual("Academy", api.app_area_from_url("/academy/2/chapter/7"))
        self.assertEqual("Academy", api.app_area_from_url("/apps/academy/2"))
        self.assertEqual("Academy", api.app_area_from_feedback_text("Improve Deeter Academy chapter layout"))
        self.assertEqual("Academy", api.normalize_app_feedback_area("Academy"))
        self.assertEqual("Academy", api.normalize_app_feedback_area("academy lessons"))

    def test_academy_routes_render_with_academy_app_context(self):
        from apps.academy import routes

        env = ui.templates(Path("apps/academy/templates"))
        prev = routes.templates
        routes.templates = env
        try:
            resp = routes.render("academy_home.html", ready=[], campaigns=[], progress={"xp": 0, "streak": 0, "badges": []}, review_count=0)
            html = resp.body.decode("utf-8")
            self.assertIn('data-accent="academy"', html)
            self.assertIn('href="/academy" data-app="academy" aria-current="page"', html)
        finally:
            routes.templates = prev


if __name__ == "__main__":
    unittest.main()
