"""Studio #302: Kitchen read pages use lightweight, batched recipe visibility."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.kitchen.cookbooks import CookbookStore
from database import Database, reset_current_user_id, set_current_user_id


class KitchenReadPathTests(unittest.TestCase):
    def test_week_and_library_skip_maintenance_and_heavy_context(self):
        import api

        lightweight = {"complete_meals": []}
        request = type("Request", (), {
            "state": type("State", (), {"current_user": {"id": 7}})(),
            "query_params": {},
        })()
        with patch.object(api, "get_kitchen_meals_context", return_value=lightweight) as load, \
             patch.object(api, "get_recipe_app_context", side_effect=AssertionError("heavy context loaded")), \
             patch.object(api, "run_recipe_app_maintenance", side_effect=AssertionError("maintenance ran")), \
             patch.object(api, "kitchen_library_meals", return_value=[]), \
             patch.object(api, "planned_meal_rows", return_value=[]), \
             patch.object(api.shopping, "active_summaries", return_value=[]), \
             patch.object(api, "thanksgiving_summary", return_value=None):
            self.assertEqual(api.kitchen_week_page(request).status_code, 200)
            self.assertEqual(api.kitchen_library_page(request).status_code, 200)
        self.assertEqual(load.call_count, 2)

    def test_library_filter_never_calls_per_meal_can_view(self):
        import api

        meals = {"complete_meals": [
            {"id": 1, "status": "ready", "display_title": "Mine"},
            {"id": 2, "status": "ready", "display_title": "Hidden"},
        ]}
        with patch.object(CookbookStore, "visible_meal_ids", return_value={1}) as batched, \
             patch.object(CookbookStore, "can_view", side_effect=AssertionError("N+1 visibility query")):
            self.assertEqual([row["id"] for row in api.kitchen_library_meals(meals, 9)], [1])
        batched.assert_called_once_with(9)


class BatchedVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio302.db"))
        self.db.init()
        self.owner = self.db.create_user("owner302@example.com", "Owner", "x", "admin")
        self.cook = self.db.create_user("cook302@example.com", "Cook", "x")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def as_user(self, user_id, fn):
        token = set_current_user_id(user_id)
        try:
            return fn()
        finally:
            reset_current_user_id(token)

    def test_batch_matches_owner_and_shared_visibility(self):
        owner_meal = self.as_user(
            self.owner,
            lambda: self.db.create_saved_recipe_meal("Owner meal", "salt", "cook", visibility="private"),
        )
        cook_meal = self.as_user(
            self.cook,
            lambda: self.db.create_saved_recipe_meal("Cook meal", "salt", "cook", visibility="private"),
        )
        store = CookbookStore(self.db)
        self.assertEqual(store.visible_meal_ids(self.owner), {owner_meal})
        self.assertEqual(store.visible_meal_ids(self.cook), {cook_meal})
        self.assertTrue(self.as_user(
            self.owner,
            lambda: self.db.share_recipe("meal", owner_meal, self.cook, "view"),
        ))
        self.assertEqual(store.visible_meal_ids(self.cook), {owner_meal, cook_meal})


if __name__ == "__main__":
    unittest.main()
