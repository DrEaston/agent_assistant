import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from apps.kitchen.planner.store import PlannerStore, rank_meals, saturday_morning
from database import Database, reset_current_user_id, set_current_user_id


class Studio116MealPlanningTests(unittest.TestCase):
    def test_studio_116_suggestions_avoid_recent_disliked_and_repetitive_proteins(self):
        meals = [
            {"id": 1, "title": "Chicken soup", "ingredients_text": "chicken", "is_favorite": 1},
            {"id": 2, "title": "Chicken tacos", "ingredients_text": "chicken"},
            {"id": 3, "title": "Beef bowls", "ingredients_text": "beef"},
            {"id": 4, "title": "Pork chops", "ingredients_text": "pork"},
            {"id": 5, "title": "Fish tacos", "ingredients_text": "fish"},
        ]
        picked = rank_meals(meals, recent_ids=[4], feedback=[{"source_id": 5, "feedback": "Didn't like it"}], count=3)
        self.assertEqual({meal["id"] for meal in picked}, {1, 2, 3})
        self.assertEqual(picked[0]["id"], 1)
        self.assertEqual(picked[1]["id"], 3)  # variety before a second chicken recipe

    def test_studio_116_proposal_is_saved_per_person_and_week(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(str(Path(folder) / "test.db"))
            db.init()
            store = PlannerStore(db)
            token = set_current_user_id(7)
            try:
                store.save("2026-12-14", [3, 8])
                self.assertEqual(store.get("2026-12-14")["meal_ids"], [3, 8])
                store.mark_used("2026-12-14")
                self.assertTrue(store.get("2026-12-14")["used_at"])
            finally:
                reset_current_user_id(token)
                db.conn.close()

    def test_personal_scores_rank_with_variety_and_hard_exclusions(self):
        meals = [
            {"id": 1, "title": "Chicken soup", "ingredients_text": "chicken"},
            {"id": 2, "title": "Chicken tacos", "ingredients_text": "chicken"},
            {"id": 3, "title": "Beef bowls", "ingredients_text": "beef"},
            {"id": 4, "title": "Fish tacos", "ingredients_text": "fish"},
        ]
        picked = rank_meals(meals, count=3, personal_scores={1: .9, 2: .8, 3: .6, 4: 1.0}, hard_excluded=[4])
        self.assertEqual([1, 3, 2], [meal["id"] for meal in picked])

    def test_studio_116_notification_window_is_saturday_morning(self):
        self.assertTrue(saturday_morning(datetime(2026, 12, 12, 8)))
        self.assertFalse(saturday_morning(datetime(2026, 12, 12, 13)))
        self.assertFalse(saturday_morning(datetime(2026, 12, 11, 8)))


if __name__ == "__main__":
    unittest.main()
