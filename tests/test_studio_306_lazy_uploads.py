import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import api
from cloud_persistence import CloudStoragePersistence
from recipe_ocr_service import RecipeOCRService


class LazyUploadPersistenceTests(unittest.TestCase):
    def test_fetches_one_upload_atomically_and_uses_local_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = Path(tmp) / "uploads"
            persistence = CloudStoragePersistence("bucket", "test.db", uploads)
            blob = Mock()
            blob.exists.return_value = True
            blob.download_to_filename.side_effect = lambda filename: Path(filename).write_bytes(b"photo")
            bucket = Mock()
            bucket.blob.return_value = blob
            persistence._bucket = bucket

            path = persistence.ensure_upload_local("recipe_images/photo.jpg")
            self.assertEqual(path.read_bytes(), b"photo")
            self.assertEqual(bucket.blob.call_args.args[0], "dieter/uploads/recipe_images/photo.jpg")

            self.assertEqual(persistence.ensure_upload_local("recipe_images/photo.jpg"), path)
            self.assertEqual(blob.download_to_filename.call_count, 1)

    def test_missing_and_unsafe_upload_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            persistence = CloudStoragePersistence("bucket", "test.db", Path(tmp) / "uploads")
            bucket = Mock()
            bucket.blob.return_value.exists.return_value = False
            persistence._bucket = bucket

            self.assertIsNone(persistence.ensure_upload_local("missing.jpg"))
            self.assertIsNone(persistence.ensure_upload_local("../secret.txt"))
            self.assertIsNone(persistence.ensure_upload_local(Path(tmp) / "absolute.jpg"))


class LazyUploadRouteTests(unittest.TestCase):
    def client(self):
        client = TestClient(api.app)
        client.cookies.set(api.SESSION_COOKIE_NAME, "test-session")
        return client

    def signed_in(self):
        return patch.object(
            api.db,
            "get_session_user",
            return_value={"id": 1, "role": "member", "status": "active"},
        )

    def test_route_fetches_then_serves_with_browser_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "photo.jpg"

            def fetch(_relative):
                path.write_bytes(b"image")
                return path

            with self.signed_in(), patch.object(
                api.cloud_persistence, "ensure_upload_local", side_effect=fetch
            ) as ensure:
                response = self.client().get("/uploads/recipe_images/photo.jpg")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"image")
            self.assertEqual(response.headers["cache-control"], "private, max-age=86400")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            ensure.assert_called_once_with("recipe_images/photo.jpg")

    def test_route_returns_404_for_missing_upload(self):
        with self.signed_in(), patch.object(api.cloud_persistence, "ensure_upload_local", return_value=None):
            response = self.client().get("/uploads/missing.jpg")
        self.assertEqual(response.status_code, 404)

    def test_route_rejects_path_traversal(self):
        with self.signed_in(), patch.object(api.cloud_persistence, "ensure_upload_local", return_value=None):
            response = self.client().get("/uploads/%2E%2E/secret.txt")
        self.assertEqual(response.status_code, 404)

    def test_startup_does_not_restore_all_uploads(self):
        source = Path(api.__file__).read_text(encoding="utf-8")
        startup = source[source.index("cloud_persistence ="):source.index("def prepare_database")]
        self.assertNotIn("restore_uploads(", startup)


class LazyUploadReaderTests(unittest.TestCase):
    def test_ocr_fetches_a_missing_image_before_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = Path(tmp)
            expected = uploads / "recipe_images/card.jpg"

            def fetch(_relative):
                expected.parent.mkdir(parents=True)
                expected.write_bytes(b"card")
                return expected

            service = RecipeOCRService(uploads, fetch)
            self.assertEqual(service._local_image_path("recipe_images/card.jpg"), expected)
            self.assertTrue(expected.exists())

    def test_thumbnail_fetches_missing_candidates_on_demand(self):
        meal = {"id": 1, "thumbnail_candidates": "recipe_images/missing.jpg"}
        with patch.object(api.cloud_persistence, "ensure_upload_local", return_value=None) as ensure:
            self.assertEqual(api.build_recipe_thumbnail_url(meal), "/uploads/recipe_images/missing.jpg")
        ensure.assert_called_once_with("recipe_images/missing.jpg")


if __name__ == "__main__":
    unittest.main()
