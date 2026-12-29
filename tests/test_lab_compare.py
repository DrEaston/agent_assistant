"""Studio #422: admin-only, browser-local Calcium and Kiwi comparators."""
import re
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.lab_compare import routes


class LabCompareTests(unittest.TestCase):
    def client(self, admin):
        routes.configure(lambda request: admin)
        app = FastAPI()
        app.include_router(routes.router)
        return TestClient(app)

    def tearDown(self):
        routes.configure(lambda request: False)

    def test_non_admin_gets_403(self):
        client = self.client(False)
        for name in ("calcium", "kiwi"):
            self.assertEqual(client.get(f"/lab/compare/{name}").status_code, 403)

    def test_admin_renders_themed_local_page_with_demo(self):
        client = self.client(True)
        for name in ("calcium", "kiwi"):
            response = client.get(f"/lab/compare/{name}")
            self.assertEqual(response.status_code, 200)
            html = response.text
            self.assertIn("deeter-theme", html)
            self.assertIn("prefers-color-scheme:dark", html)
            self.assertIn('href="/lab"', html)
            self.assertIn("demo", html.lower())
            self.assertIn("default-src 'none'", html)  # page itself cannot reach the network
            self.assertNotRegex(html, r"<form|fetch\(|XMLHttpRequest|https?://[^\s\"']*\.(js|css)")
            self.assertIsNone(re.search(r"<script[^>]+src=", html))

    def test_unknown_page_404_and_no_upload_routes(self):
        self.assertEqual(self.client(True).get("/lab/compare/other").status_code, 404)
        for route in routes.router.routes:
            self.assertEqual(route.methods, {"GET"})

    def test_standalone_files_untouched(self):
        for path in routes.PAGES.values():
            self.assertNotIn("deeter-theme", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
