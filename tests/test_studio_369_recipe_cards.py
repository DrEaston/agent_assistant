"""Studio #369: recipe cards use bake photos and keep long titles clear of metadata."""

import unittest
from unittest.mock import MagicMock, patch

import api
from apps.kitchen import pages


class RecipeCardTests(unittest.TestCase):
    def test_bake_header_photo_is_preferred_for_library_card(self):
        meal = {
            "id": 74605,
            "display_title": "Sourdough",
            "thumbnail_url": "/apps/recipes/meals/74605/thumbnail?v=old",
            "bake_header_image_url": "/kitchen/bakes/bake-cover/image",
        }

        row = pages.library_rows([meal])[0]

        self.assertEqual(row["image_url"], "/kitchen/bakes/bake-cover/image")

    def test_library_loads_selected_bake_header_for_each_visible_recipe(self):
        request = type("Request", (), {
            "state": type("State", (), {"current_user": {"id": 7}})(),
        })()
        meal = {"id": 74605, "display_title": "Sourdough", "display_ingredients_text": "flour"}
        cookbook = MagicMock()
        cookbook.lineage.return_value = {"parent_owner_name": "Curtis"}
        bakes = MagicMock()
        bakes.header_for_user.return_value = {"image_url": "/kitchen/bakes/bake-cover/image"}
        with patch.object(api, "get_kitchen_meals_context", return_value={}), \
             patch.object(api, "planned_meal_rows", return_value=[]), \
             patch.object(api, "kitchen_library_meals", return_value=[meal]), \
             patch.object(api, "CookbookStore", return_value=cookbook), \
             patch.object(api, "BakePosts", return_value=bakes), \
             patch.object(api.media_connector, "store", return_value=MagicMock()):
            html = api.kitchen_library_page(request).body.decode()

        bakes.header_for_user.assert_called_once_with("meal", 74605, 7)
        self.assertIn('src="/kitchen/bakes/bake-cover/image"', html)

    def test_long_title_and_maintenance_are_grouped_in_card_copy(self):
        html = pages.library_page(meals=[{
            "id": 74605,
            "display_title": "An especially long olive and rosemary sourdough title",
            "display_ingredients_text": "flour",
            "maintenance": {"status": "maintained", "maintainer_name": "Cook"},
            "source_label": "Cook",
        }]).body.decode()

        copy_start = html.index('<div class="recipe-card-copy">')
        copy_end = html.index("</div>", copy_start)
        self.assertIn("An especially long olive and rosemary sourdough title", html[copy_start:copy_end])
        self.assertIn("Maintained by Cook", html[copy_start:copy_end])


if __name__ == "__main__":
    unittest.main()
