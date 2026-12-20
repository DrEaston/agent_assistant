import unittest
from unittest import mock

from fastapi.testclient import TestClient

import api
from core import ui


class StaticCacheTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)

    def test_versioned_assets_are_immutable(self):
        response = self.client.get("/static/ui/dieter.css?v=abc")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "public, max-age=31536000, immutable")

    def test_unversioned_assets_have_short_cache(self):
        response = self.client.get("/static/ui/dieter.css")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "public, max-age=3600")

    def test_asset_url_hash_is_memoized(self):
        ui.asset_url.cache_clear()
        with mock.patch.object(ui.Path, "read_bytes", autospec=True, return_value=b"same") as read_bytes:
            first = ui.asset_url("dieter.css")
            second = ui.asset_url("dieter.css")
        self.assertEqual(first, second)
        self.assertEqual(read_bytes.call_count, 1)
        ui.asset_url.cache_clear()


if __name__ == "__main__":
    unittest.main()
