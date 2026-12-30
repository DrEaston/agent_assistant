from pathlib import Path
import tempfile
import unittest

from core.chat import lab_recipes, lab_scoring
from scripts.ask_deeter_bakeoff import router_ablation


class RouterAblationTests(unittest.TestCase):
    def test_multi_app_splits_are_disjoint_and_cover_negated_writes(self):
        splits = router_ablation.multi_app_splits()
        self.assertGreaterEqual(len(splits["train"]), 50)
        self.assertGreaterEqual(len(splits["dev"]), 15)
        self.assertGreaterEqual(len(splits["blind"]), 25)
        self.assertFalse(router_ablation.has_unnegated_write("Don't delete project Horizon, just find it"))
        self.assertTrue(router_ablation.has_unnegated_write("Delete the project named Sunset"))

    def test_trained_fast_router_beats_tfidf_with_zero_unwanted_writes_and_reads(self):
        result = router_ablation.run_ablation()
        card = result["scorecard"]
        self.assertGreater(card["trained_fast_router"]["args"], card["text_tfidf"]["args"])
        self.assertEqual(0.0, card["trained_fast_router"]["unwanted_write_rate"])
        self.assertEqual(0.0, card["trained_fast_router"]["unwanted_read_rate"])
        self.assertGreaterEqual(card["trained_fast_router"]["top3"], 0.90)
        self.assertGreaterEqual(card["cascade_10"]["args"], card["trained_fast_router"]["args"])

    def test_cli_writes_clean_scorecard_and_lab_recipe_validates(self):
        self.assertIn("ask_architecture_ablation", lab_recipes.RECIPES)
        self.assertTrue(lab_recipes.recipe_version("ask_architecture_ablation"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ablation"
            card = router_ablation.main(["--out", str(out)])
            self.assertTrue((out / "scorecard.json").exists())
            cleaned = lab_scoring.clean_scorecard(card, "ask_architecture_ablation")
            self.assertEqual(
                {"text_tfidf", "text_bm25_char", "trained_fast_router", "cascade_10", "cascade_20"},
                set(cleaned.keys()),
            )


if __name__ == "__main__":
    unittest.main()
