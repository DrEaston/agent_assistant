"""Studio #416: Visual Edit Mode: admin-only layout API, validation, homepage wiring."""

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from apps.public_site import routes
from core.ui import page_layouts
from database import Database


class _User:
    role = None


def _app(db):
    app = FastAPI()

    @app.middleware("http")
    async def who(request: Request, call_next):
        role = request.headers.get("x-test-role")
        request.state.current_user = {"role": role, "status": "active"} if role else None
        return await call_next(request)

    is_admin = lambda request: bool(request.state.current_user and request.state.current_user["role"] == "admin")
    page_layouts.configure(db, is_admin)
    routes.configure(is_admin)
    app.include_router(page_layouts.router)
    app.include_router(routes.site_router)
    app.include_router(routes.router)
    app.include_router(routes.published_router)
    return TestClient(app)


class CleanTests(unittest.TestCase):
    def test_keeps_only_known_structured_data(self):
        out = page_layouts.clean({"mode": "free", "order": ["hero", "hero", "memory"], "hidden": ["pillars"],
                                  "free": {"hero": {"x": 20.4, "y": -5, "w": 99999}}, "script": "<script>x</script>",
                                  "styles": {"hero": {"accent_color": "TRAINER", "gradient_enabled": True,
                                                      "gradient_alpha": 99, "gradient_angle": 90, "evil": "x"}}})
        self.assertEqual(out["order"], ["hero", "memory"])
        self.assertEqual(out["free"]["hero"], {"x": 20, "y": -5, "w": 4000})
        self.assertEqual(out["styles"]["hero"], {"accent_color": "trainer", "gradient_enabled": True,
                                                 "gradient_alpha": 30, "gradient_angle": 90})
        self.assertNotIn("script", out)

    def test_text_is_plain_and_custom_kinds_are_fixed(self):
        out = page_layouts.clean({"texts": {"hero": {"0": "Hi <script>alert(1)</script> there"}},
                                  "custom": [{"id": "custom-abc123", "kind": "card", "title": "<b>T</b>", "body": "x"}]})
        self.assertNotIn("<", json.dumps(out))
        self.assertEqual(out["texts"]["hero"]["0"], "Hi scriptalert(1)/script there")
        with self.assertRaises(page_layouts.LayoutError):
            page_layouts.clean({"custom": [{"id": "custom-abc123", "kind": "script"}]})

    def test_rejects_css_injection_and_bad_ids(self):
        for bad in ({"styles": {"hero": {"accent_color": "red; background:url(x)"}}},
                    {"styles": {"hero": {"gradient_from": "url(javascript:x)"}}},
                    {"order": ['x"><img src=x>']}, {"mode": "evil"}, {"free": {"hero": "x"}},
                    {"custom": [{"id": "hero", "kind": "card"}]}, {"styles": {"a b": {}}}, []):
            with self.assertRaises(page_layouts.LayoutError, msg=bad):
                page_layouts.clean(bad)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.client = _app(self.db)
        self.admin = {"x-test-role": "admin"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_admin_can_use_the_layout_api(self):
        url = "/api/admin/page-layouts/deeter_home"
        for headers in ({}, {"x-test-role": "member"}):
            self.assertEqual(self.client.get(url, headers=headers).status_code, 403)
            self.assertEqual(self.client.post(url, json={"layout": {}}, headers=headers).status_code, 403)
            self.assertEqual(self.client.delete(url, headers=headers).status_code, 403)

    def test_round_trip_and_reset(self):
        url = "/api/admin/page-layouts/deeter_home"
        layout = {"order": ["memory", "hero"], "hidden": ["pillars"], "styles": {"_page": {"gradient_enabled": True, "gradient_alpha": 10}}}
        saved = self.client.post(url, json={"layout": layout}, headers=self.admin)
        self.assertEqual(saved.status_code, 200)
        got = self.client.get(url, headers=self.admin).json()["layout"]
        self.assertEqual(got["order"], ["memory", "hero"])
        self.assertEqual(page_layouts.get("deeter_home")["hidden"], ["pillars"])
        self.assertTrue(self.client.delete(url, headers=self.admin).json()["had_layout"])
        self.assertIsNone(self.client.get(url, headers=self.admin).json()["layout"])

    def test_bad_layout_is_422_and_not_saved(self):
        url = "/api/admin/page-layouts/deeter_home"
        bad = self.client.post(url, json={"layout": {"styles": {"hero": {"accent_color": "red;x"}}}}, headers=self.admin)
        self.assertEqual(bad.status_code, 422)
        self.assertIsNone(page_layouts.get("deeter_home"))
        self.assertEqual(self.client.post(url, content=b"nope", headers=self.admin).status_code, 422)
        self.assertEqual(self.client.get("/api/admin/page-layouts/Bad-Key", headers=self.admin).status_code, 404)


class HomepageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = _app(Database(str(Path(self.tmp.name) / "t.db")))
        self.admin = {"x-test-role": "admin"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_site_is_admin_only_and_has_edit_mode(self):
        self.assertEqual(self.client.get("/site").status_code, 404)
        self.assertEqual(self.client.get("/site", headers={"x-test-role": "member"}).status_code, 404)
        page = self.client.get("/site", headers=self.admin)
        self.assertEqual(page.status_code, 200)
        self.assertIn("visual_editor.js", page.text)
        self.assertIn('data-visual-canvas="deeter_home"', page.text)
        self.assertIn("noindex", page.headers["x-robots-tag"])

    def test_public_pages_never_get_the_editor(self):
        for path, headers in (("/", {"host": "deeter.ai"}), (routes.PREFIX + "/", {}), (routes.PREFIX + "/editor", {})):
            text = self.client.get(routes.PUBLISHED_PREFIX + "/" if path == "/" else path, headers=headers).text
            self.assertNotIn("visual_editor.js", text, path)
            self.assertNotIn("data-visual-editor", text, path)
        self.assertIn("visual_editor.js", self.client.get(routes.PREFIX + "/editor", headers=self.admin).text)
        self.assertIn("visual_editor.js", self.client.get(routes.PREFIX + "/", headers=self.admin).text)

    def test_saved_layout_is_applied_on_the_public_homepage(self):
        self.client.post("/api/admin/page-layouts/deeter_home", headers=self.admin,
                         json={"layout": {"order": ["memory", "hero"], "texts": {"hero": {"1": "Hello </script><b>"}}}})
        text = self.client.get(routes.PUBLISHED_PREFIX + "/", headers={"host": "deeter.ai"}).text
        self.assertIn('data-visual-layout="deeter_home"', text)
        self.assertIn("visual_layout.js", text)
        self.assertNotIn("</script><b>", text)
        self.assertNotIn("visual_editor.js", text)

    def test_blocks_are_marked_on_the_home_page_only(self):
        home = self.client.get(routes.PUBLISHED_PREFIX + "/").text
        for block in ("hero", "demos", "card-trainer", "card-kitchen", "card-studio", "memory"):
            self.assertIn(f'data-visual-block="{block}"', home)
        self.assertNotIn("data-visual-canvas", self.client.get(routes.PUBLISHED_PREFIX + "/kitchen").text)


if __name__ == "__main__":
    unittest.main()
