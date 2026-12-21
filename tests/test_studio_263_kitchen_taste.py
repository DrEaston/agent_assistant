"""Studio #263: personal taste ranking, feedback and adaptation, with synthetic cooks."""

import tempfile
import unittest
from pathlib import Path

from apps.kitchen import connector as kitchen_connector
from apps.kitchen.cookbooks import CookbookStore
from apps.kitchen.shopping import router as shopping
from apps.kitchen.taste import MODEL, TasteStore, shrink
from apps.kitchen.planner.store import rank_meals
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class AsUser:
    def __init__(self, user_id):
        self.user_id = user_id

    def __enter__(self):
        self.token = set_current_user_id(self.user_id)

    def __exit__(self, *_):
        reset_current_user_id(self.token)


class Studio263KitchenTasteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "taste.db"))
        self.db.init()
        self.ann = self.db.create_user("ann@example.com", "Ann", "x")
        self.ben = self.db.create_user("ben@example.com", "Ben", "x")
        self.taste = TasteStore(self.db)
        with AsUser(self.ann):
            self.shared = self.db.create_saved_recipe_meal(
                "Peanut noodles", "noodles\npeanut butter\nsoy sauce", "Boil 10 minutes. Serves 4.", "private")
            self.plain = self.db.create_saved_recipe_meal("Plain rice", "rice\nwater", "Simmer 20 minutes.", "private")
            self.db.share_recipe("meal", self.shared, self.ben, "view")

    def tearDown(self):
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_263_two_cooks_get_different_explainable_scores_from_own_data(self):
        with AsUser(self.ann):
            self.taste.set_pref("ingredient", "peanut butter", "like")
            self.taste.record_feedback(self.shared, rating=5, cooked=True)
            self.db.set_recipe_favorite("meal", self.shared, True)
            ann = self.taste.recommend()
        with AsUser(self.ben):
            self.taste.set_pref("ingredient", "peanut butter", "exclude")
            ben = self.taste.recommend()
        self.assertEqual(self.shared, ann["recommendations"][0]["recipe_id"])
        self.assertGreater(ann["recommendations"][0]["score"], 0)
        names = {c["name"]: c for c in ann["recommendations"][0]["components"]}
        self.assertEqual("explicit", names["rating"]["source"])
        self.assertEqual(MODEL["version"], ann["model"])
        self.assertEqual([], [r for r in ben["recommendations"] if r["recipe_id"] == self.shared])
        self.assertEqual(self.shared, ben["excluded"][0]["recipe_id"])
        self.assertIn("cannot confirm", ben["note"])

    def test_studio_263_isolation_denied_access_and_revocation(self):
        with AsUser(self.ben):
            self.assertIsNone(self.taste.record_feedback(self.plain, rating=5))
            self.assertIsNone(self.taste.adapt_preview(self.plain))
            self.assertIsNone(self.taste.save_adapted(self.plain, "x", "y", confirmed=True))
            self.assertIsNotNone(self.taste.record_feedback(self.shared, rating=1))
            self.assertEqual([], self.taste.prefs())
        with AsUser(self.ann):
            self.assertEqual([], self.taste._events(self.ann).get(self.shared, []))
            self.assertEqual([], self.taste.profile()["explicit"])
            self.db.unshare_recipe("meal", self.shared, self.ben)
        with AsUser(self.ben):
            self.assertIsNone(self.taste.adapt_preview(self.shared))
            self.assertNotIn(self.shared, [r["recipe_id"] for r in self.taste.recommend()["recommendations"]])

    def test_studio_263_shrinkage_sparse_profile_and_forgetting(self):
        self.assertAlmostEqual(0.0, shrink(0, 0, MODEL["prior_strength"]))
        with AsUser(self.ben):
            sparse = self.taste.recommend()
            self.assertTrue(sparse["sparse_profile"])
            self.assertTrue(all(r["score"] <= MODEL["weights"]["maintenance"]
                                for r in sparse["recommendations"]))
            self.taste.record_feedback(self.shared, rating=5)
            one = self.taste.recommend()["recommendations"][0]["components"][0]["value"]
            for _ in range(9):
                self.taste.record_feedback(self.shared, rating=5)
            ten = self.taste.recommend()["recommendations"][0]["components"][0]["value"]
            self.assertLess(one, ten)
            self.assertLess(ten, 1.0)
            first = self.taste.recommend()
            self.assertEqual(first, self.taste.recommend())  # reproducible
            self.taste.set_pref("ingredient", "soy sauce", "exclude")
            self.assertEqual(1, len(self.taste.recommend()["excluded"]))
            self.assertTrue(self.taste.forget_pref("ingredient", "soy sauce"))
            self.assertEqual([], self.taste.recommend()["excluded"])
            with self.assertRaises(ValueError):
                self.taste.set_pref("ingredient", "x", "guess")

    def test_maintenance_is_explained_without_bypassing_hard_exclusions(self):
        with AsUser(self.ben):
            self.taste.set_pref("ingredient", "peanut butter", "exclude")
            result = self.taste.recommend()
            self.assertIn(self.shared, [row["recipe_id"] for row in result["excluded"]])
        with AsUser(self.ann):
            result = self.taste.recommend()
            plain = next(row for row in result["recommendations"] if row["recipe_id"] == self.plain)
            component = next(c for c in plain["components"] if c["name"] == "maintenance")
            self.assertEqual(MODEL["weights"]["maintenance"], component["contribution"])

    def test_studio_263_context_household_and_inferred_preferences(self):
        with AsUser(self.ben):
            self.taste.set_pref("equipment", "oven", "have")
            self.taste.set_household(2)
            ranked = self.taste.recommend(max_minutes=15)["recommendations"]
            self.assertEqual(self.shared, ranked[0]["recipe_id"])  # 10 minutes fits, rice (20) does not
            self.assertIn("0.50", self.taste.adapt_preview(self.shared)["servings_note"])
        with AsUser(self.ann):
            for i in range(3):
                rid = self.db.create_saved_recipe_meal(f"Fennel dish {i}", "fennel\nsalt", "Cook.", "private")
                self.taste.record_feedback(rid, rating=1)
            inferred = self.taste.profile()["inferred"]
            self.assertTrue(any(i["value"] == "fennel" and i["lean"] == "dislike" and i["source"] == "inferred"
                                for i in inferred))
            self.taste.set_pref("ingredient", "fennel", "like")  # explicit correction overrides the inference
            self.assertFalse(any(i["value"] == "fennel" for i in self.taste.profile()["inferred"]))

    def test_studio_263_adapted_variation_needs_confirmation_and_keeps_original(self):
        with AsUser(self.ben):
            self.taste.set_pref("ingredient", "peanut butter", "dislike")
            preview = self.taste.adapt_preview(self.shared)
            self.assertEqual("Ann", preview["attribution"])
            self.assertEqual("peanut butter", preview["suggestions"][0]["ingredient"])
            with self.assertRaises(ValueError):
                self.taste.save_adapted(self.shared, "noodles\nsesame paste", "Boil.", confirmed=False)
            copy_id = self.taste.save_adapted(self.shared, "noodles\nsesame paste", "Boil.", confirmed=True)
            self.assertNotEqual(self.shared, copy_id)
            self.assertEqual(self.ben, self.db.get_recipe_complete_meal(copy_id)["user_id"])
            self.assertTrue(CookbookStore(self.db).lineage("meal", copy_id))
        with AsUser(self.ann):
            original = self.db.get_recipe_complete_meal(self.shared)
            self.assertIn("peanut butter", original["ingredients_text"])
            self.assertIsNone(self.db.get_recipe_complete_meal(copy_id))

    def test_studio_263_connector_tools(self):
        shopping._state["db"] = self.db
        with AsUser(self.ann):
            kitchen_connector.set_taste({"category": "ingredient", "value": "soy sauce", "stance": "exclude"})
            kitchen_connector.record_cook_feedback({"recipe_id": self.plain, "rating": 4})
            out = kitchen_connector.recommend_recipes({})
            self.assertEqual(self.plain, out["recommendations"][0]["recipe_id"])
            with self.assertRaises(ToolError):
                kitchen_connector.set_taste({"category": "ingredient", "value": "x", "stance": "nope"})
            with self.assertRaises(ToolError):
                kitchen_connector.save_adapted_variation({"recipe_id": self.plain, "confirmed": False})
        with AsUser(self.ben):
            with self.assertRaises(ToolError):
                kitchen_connector.record_cook_feedback({"recipe_id": self.plain, "rating": 5})

    def test_studio_263_week_plan_uses_each_cooks_scores_and_never_hard_exclusions(self):
        with AsUser(self.ann):
            self.taste.record_feedback(self.shared, rating=5, cooked=True)
            ann_rank = self.taste.recommend()
            meals = [dict(row) for row in self.db.get_recipe_complete_meals()]
            ann_plan = rank_meals(meals, count=1,
                                  personal_scores={r["recipe_id"]: r["score"] for r in ann_rank["recommendations"]},
                                  hard_excluded=[r["recipe_id"] for r in ann_rank["excluded"]])
            self.db.share_recipe("meal", self.plain, self.ben, "view")
        with AsUser(self.ben):
            self.taste.set_pref("ingredient", "peanut butter", "exclude")
            self.taste.record_feedback(self.plain, rating=5, cooked=True)
            ben_rank = self.taste.recommend()
            meals = [dict(row) for row in self.db.get_recipe_complete_meals()]
            ben_plan = rank_meals(meals, count=1,
                                  personal_scores={r["recipe_id"]: r["score"] for r in ben_rank["recommendations"]},
                                  hard_excluded=[r["recipe_id"] for r in ben_rank["excluded"]])
        self.assertEqual(self.shared, ann_plan[0]["id"])
        self.assertEqual(self.plain, ben_plan[0]["id"])

    def test_studio_263_contextual_plan_is_preview_only_and_does_not_guess_budget(self):
        shopping._state["db"] = self.db
        with AsUser(self.ann):
            self.taste.record_feedback(self.shared, rating=5, cooked=True)
            result = kitchen_connector.recommend_meal_plan(
                {"count": 1, "max_minutes": 15, "servings": 4, "budget": 80})
        self.assertEqual(self.shared, result["meals"][0]["recipe_id"])
        self.assertEqual(15, result["context"]["max_minutes"])
        self.assertFalse(result["budget"]["scored"])
        self.assertIn("suggestion only", result["next_step"])


if __name__ == "__main__":
    unittest.main()
