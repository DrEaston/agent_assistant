import unittest

from apps.kitchen.search import rank_recipes, score_recipe


class KitchenSearchTests(unittest.TestCase):
    def setUp(self):
        self.recipes = [
            {"id": 1, "title": "Sourdough", "ingredients_text": "flour water salt"},
            {"id": 2, "title": "Sourdough Pancakes", "ingredients_text": "starter flour"},
            {"id": 3, "title": "Tomato Soup", "ingredients_text": "tomato stock"},
            {"id": 4, "title": "Summer Salad", "ingredients_text": "chickpeas cucumber"},
        ]

    def ids(self, query):
        return [row["id"] for row in rank_recipes(self.recipes, query)]

    def test_everyday_extra_word_and_typo_find_sourdough(self):
        self.assertEqual(1, self.ids("sourdough bread")[0])
        self.assertIn(1, self.ids("sourdogh"))

    def test_exact_title_wins_and_title_variations_follow(self):
        self.assertEqual([1, 2], self.ids("sourdough"))

    def test_synonym_and_ingredient_search(self):
        self.assertIn(4, self.ids("garbanzo"))
        self.assertIn(1, self.ids("bread"))

    def test_unrelated_query_has_no_matches(self):
        self.assertEqual([], self.ids("lobster"))
        self.assertEqual(0, score_recipe(self.recipes[2], "bread"))

    def test_maintenance_breaks_relevant_ties_but_not_exact_or_irrelevant_matches(self):
        recipes = [
            {"id": 1, "title": "Tomato soup"},
            {"id": 2, "title": "Tomato stew", "is_owner": True,
             "maintenance": {"status": "maintained"}},
            {"id": 3, "title": "Lobster", "is_owner": True,
             "maintenance": {"status": "maintained"}},
        ]
        self.assertEqual([2, 1], [row["id"] for row in rank_recipes(recipes, "tomato")])
        self.assertEqual(1, rank_recipes(recipes, "tomato soup")[0]["id"])
        self.assertNotIn(3, [row["id"] for row in rank_recipes(recipes, "tomato")])


if __name__ == "__main__":
    unittest.main()
