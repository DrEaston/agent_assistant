"""Studio #378: phone proposal actions and complete desktop recipe editing."""

import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

import api
from apps.kitchen import pages


class RecipeEditingTests(unittest.TestCase):
    def test_pending_card_has_prominent_save_action(self):
        html = pages.recipe_page(
            meal={"id": 42, "title": "Rolls"}, sections=[], pending_cards=[{
                "id": "pending-card", "title": "Change icing", "reason": "A little looser",
                "diffs": [], "save_url": "/save", "discard_url": "/discard",
            }],
        ).body.decode()

        self.assertIn("Review this change", html)
        self.assertIn(">Save this change</button>", html)
        self.assertIn('action="/save"', html)

    def test_owner_details_page_edits_every_recipe_field(self):
        template = api.jinja_env.get_template("recipe_meal_detail.html")
        with patch.object(api, "current_app_shell", return_value=None):
            html = template.render({
                "request": type("Request", (), {
                    "state": type("State", (), {"current_user": None})(),
                    "url": type("Url", (), {"path": "/apps/recipes/meals/42/details"})(),
                })(),
                "meal": {"id": 42, "is_owner": True, "title": "Rolls", "display_title": "Rolls",
                         "display_ingredients_text": "flour", "display_instructions_text": "Bake.\nMake ahead overnight.",
                         "status": "ready", "catalogue_label": "Saved", "quality_notes": [],
                         "show_bake_mode": False, "is_favorite": False, "has_dieter_edits": False},
                "recipe_app": {}, "lineage": None, "forks": [], "cooked_prompt": False,
                "recipe_tips": type("Tips", (), {"tips": [], "steps": []})(), "change_log": [],
                "ingredient_sections": [], "sectioned_ingredient_values": {}, "recipe_shares": [],
            })

        self.assertIn('name="title"', html)
        self.assertIn('name="ingredients_text"', html)
        self.assertIn('name="instructions_text"', html)
        self.assertIn("Steps and make-ahead notes", html)

    def test_manual_edit_saves_all_fields_and_records_history(self):
        database = MagicMock()
        database.get_recipe_complete_meal.return_value = {
            "id": 42, "title": "Old rolls", "ingredients_text": "old flour",
            "instructions_text": "old steps", "user_id": 7,
        }
        database.update_recipe_complete_meal_edits.return_value = True
        with patch.object(api, "db", database), patch.object(
            api, "prepare_recipe_complete_meals", return_value=[{
                "display_title": "Old rolls", "display_ingredients_text": "old flour",
                "display_instructions_text": "old steps",
            }],
        ):
            response = api.save_recipe_meal_details_form(42, "New rolls", "new flour", "new steps")

        self.assertEqual(response.status_code, 303)
        database.update_recipe_complete_meal_edits.assert_called_once_with(
            42, title="New rolls", ingredients_text="new flour", instructions_text="new steps",
        )
        self.assertEqual(database.add_recipe_change_log.call_args.args[4], [
            "title", "ingredients_text", "instructions_text",
        ])

    def test_manual_edit_rejects_non_owner(self):
        database = MagicMock()
        database.get_recipe_complete_meal.return_value = {"id": 42, "title": "Rolls"}
        database.update_recipe_complete_meal_edits.return_value = False
        with patch.object(api, "db", database), patch.object(
            api, "prepare_recipe_complete_meals", return_value=[{
                "display_title": "Rolls", "display_ingredients_text": "flour",
                "display_instructions_text": "steps",
            }],
        ):
            with self.assertRaises(HTTPException) as caught:
                api.save_recipe_meal_details_form(42, "New", "new flour", "new steps")

        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
