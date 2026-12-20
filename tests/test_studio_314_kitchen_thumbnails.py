"""Studio #314: recipe HTML stays I/O-free and thumbnails are generated lazily."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import api


class LazyRecipeThumbnailTests(unittest.TestCase):
    def meal(self):
        return {
            "id": 41,
            "title": "Crispy tacos",
            "thumbnail_filename": "recipe_images/tacos.jpg",
            "thumbnail_candidates": "recipe_images/tacos.jpg||recipe_images/tacos-back.jpg",
        }

    def test_prepare_meals_only_computes_cropped_url(self):
        with patch.object(api.cloud_persistence, "ensure_upload_local") as ensure, \
             patch.object(api, "_crop_food_photo_region") as crop:
            prepared = api.prepare_recipe_complete_meals([self.meal()])

        self.assertRegex(prepared[0]["thumbnail_url"], r"^/apps/recipes/meals/41/thumbnail\?v=")
        self.assertNotIn("recipe_images", prepared[0]["thumbnail_url"])
        ensure.assert_not_called()
        crop.assert_not_called()

    def test_existing_cloud_thumbnail_is_checked_before_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            stored = Path(tmp) / "stored.jpg"
            stored.write_bytes(b"small crop")
            with patch.object(api, "recipe_thumbnails_dir", Path(tmp) / "local"), \
                 patch.object(api.cloud_persistence, "ensure_upload_local", return_value=stored) as ensure, \
                 patch.object(api, "_crop_food_photo_region") as crop:
                result = api.generate_recipe_thumbnail(self.meal())

        self.assertEqual(result, stored)
        self.assertTrue(ensure.call_args.args[0].startswith("recipe_thumbnails/recipe_thumb_41_"))
        self.assertEqual(ensure.call_count, 1)
        crop.assert_not_called()

    def test_missing_cloud_thumbnail_generates_from_source_on_demand(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.jpg"
            Image.new("RGB", (1200, 900), "orange").save(source)

            def fetch(relative):
                if relative.startswith("recipe_thumbnails/"):
                    return None
                return source

            with patch.object(api, "recipe_thumbnails_dir", root / "thumbs"), \
                 patch.object(api.cloud_persistence, "ensure_upload_local", side_effect=fetch) as ensure, \
                 patch.object(api.cloud_persistence, "sync_upload_file") as sync:
                result = api.generate_recipe_thumbnail(self.meal())

            self.assertTrue(result.is_file())
            self.assertTrue(ensure.call_args_list[0].args[0].startswith("recipe_thumbnails/"))
            self.assertEqual(ensure.call_args_list[1].args[0], "recipe_images/tacos.jpg")
            sync.assert_called_once_with(result)

    def test_thumbnail_response_is_privately_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            thumbnail = Path(tmp) / "thumbnail.jpg"
            thumbnail.write_bytes(b"small crop")
            request = type("Request", (), {
                "state": type("State", (), {"current_user": {"id": 7}})(),
            })()
            with patch.object(api.db, "get_recipe_complete_meal", return_value=self.meal()), \
                 patch.object(api.CookbookStore, "can_view", return_value=True), \
                 patch.object(api, "generate_recipe_thumbnail", return_value=thumbnail):
                response = api.kitchen_recipe_thumbnail(request, 41)

        self.assertEqual(response.headers["cache-control"], "private, max-age=86400")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")


class KitchenPageThumbnailTests(unittest.TestCase):
    def test_week_and_library_render_without_thumbnail_io(self):
        meal = {
            "id": 41,
            "status": "ready",
            "display_title": "Crispy tacos",
            "thumbnail_filename": "recipe_images/tacos.jpg",
            "thumbnail_candidates": "recipe_images/tacos.jpg",
        }
        request = type("Request", (), {
            "state": type("State", (), {"current_user": {"id": 7}})(),
            "query_params": {},
        })()
        lightweight = {"complete_meals": api.prepare_recipe_complete_meals([meal])}
        with patch.object(api, "get_kitchen_meals_context", return_value=lightweight), \
             patch.object(api, "kitchen_library_meals", return_value=lightweight["complete_meals"]), \
             patch.object(api, "planned_meal_rows", return_value=[]), \
             patch.object(api.shopping, "active_summaries", return_value=[]), \
             patch.object(api, "thanksgiving_summary", return_value=None), \
             patch.object(api.cloud_persistence, "ensure_upload_local") as ensure, \
             patch.object(api, "_crop_food_photo_region") as crop:
            week = api.kitchen_week_page(request).body.decode()
            library = api.kitchen_library_page(request).body.decode()

        ensure.assert_not_called()
        crop.assert_not_called()
        self.assertNotIn("recipe_images/tacos.jpg", week + library)
        self.assertIn("/apps/recipes/meals/41/thumbnail?v=", library)
        self.assertIn('loading="lazy" decoding="async"', library)
        self.assertNotIn("recipe-card-grid", week)


if __name__ == "__main__":
    unittest.main()
