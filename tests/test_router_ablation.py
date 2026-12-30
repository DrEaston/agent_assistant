from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.chat import lab_recipes, lab_scoring
from scripts.ask_deeter_bakeoff import cases, models, router_ablation


class RouterAblationTests(unittest.TestCase):
    def test_multi_app_splits_are_disjoint_and_cover_negated_writes(self):
        splits = router_ablation.multi_app_splits()
        self.assertGreaterEqual(len(splits["train"]), 50)
        self.assertGreaterEqual(len(splits["dev"]), 15)
        self.assertGreaterEqual(len(splits["blind"]), 25)
        self.assertFalse(router_ablation.has_unnegated_write("Don't delete project Horizon, just find it"))
        self.assertTrue(router_ablation.has_unnegated_write("Delete the project named Sunset"))

    def test_hard_cases_are_deterministic_valid_and_held_out(self):
        splits = router_ablation.multi_app_splits()
        hard = splits["hard_cases"]
        self.assertEqual(hard, router_ablation.multi_app_splits()["hard_cases"])
        self.assertGreaterEqual(len(hard), 30)
        self.assertEqual(len(hard), len({cases.prompt_hash(r["prompt"]) for r in hard}))
        cases.assert_disjoint_splits(*splits.values())
        self.assertEqual({"keyword_trap", "ambiguous_clarify", "multi_intent"}, {r["tag"] for r in hard})
        for row in hard:
            self.assertTrue(cases.valid(row["expected"], row["args"], router_ablation.MULTI_APP_TOOLS))
            self.assertEqual(row["tag"] != "keyword_trap", row["expected"] == "clarify")
        for phrase, tool in (("running low on milk", "grocery_list_read"), ("running shoes", "shoe_mileage")):
            self.assertTrue(any(phrase in r["prompt"] and r["expected"] == tool for r in hard))

    def test_trained_fast_router_beats_tfidf_with_zero_unwanted_writes_and_reads(self):
        # Retain the original safety and retrieval checks on the unchanged standard split.
        splits = router_ablation.multi_app_splits()
        router = router_ablation.TrainedFastRouter().fit(splits["train"], splits["dev"])
        trained, decisions = router_ablation.evaluate_router(splits["blind"], router.predict)
        text, _ = router_ablation.evaluate_router(splits["blind"], router_ablation.BaselineTfidfRouter().predict)
        self.assertGreater(trained["args"], text["args"])
        self.assertEqual(0.0, trained["unwanted_write_rate"])
        self.assertEqual(0.0, trained["unwanted_read_rate"])
        self.assertGreaterEqual(trained["top3"], 0.90)
        cascade = router_ablation.simulate_cascade_budget(splits["blind"], decisions, 10)
        self.assertGreaterEqual(cascade["args"], trained["args"])

    def test_calibration_holds_out_only_training_rows(self):
        splits = router_ablation.multi_app_splits()
        router = router_ablation.CalibratedFastRouter()
        with patch.object(router_ablation.TrainedFastRouter, "fit", autospec=True) as fit:
            router.fit(splits["train"])
        _, training, calibration = fit.call_args.args
        self.assertTrue(calibration)
        self.assertTrue(training)
        cases.assert_disjoint_splits(training, calibration, splits["dev"], splits["blind"], splits["hard_cases"])
        for row in training + calibration:
            self.assertIn(row, splits["train"])

    def test_calibrated_router_distinguishes_clauses_and_preserves_policy(self):
        router = router_ablation.CalibratedFastRouter().fit(router_ablation.multi_app_splits()["train"])
        for prompt in ("Open my plan", "Project called Dusk; notes on lakes",
                       "Weekly meal plan plus my shopping list", "My progress and grocery list"):
            result, confidence, topk = router.predict({"prompt": prompt})
            self.assertEqual(["clarify"], result.ranked, prompt)
            self.assertLess(confidence, router.threshold)
            self.assertEqual(3, len(topk))
        result, _, _ = router.predict({"prompt": "Find recipes for rice and beans"})
        self.assertEqual("recipe_search", result.ranked[0])
        self.assertEqual({"dish": "rice and beans"}, result.args)
        for row in ({"prompt": "Erase the grocery list"}, {"prompt": "My meal plan", "allowed": False}):
            result, _, topk = router.predict(row)
            self.assertEqual(["clarify"], result.ranked)
            self.assertEqual(["clarify"], topk)

    def test_confidence_falls_with_competition_and_diffuse_predictions(self):
        router = router_ablation.CalibratedFastRouter()

        def confidence(**scores):
            probs = [scores.get(label, 0) for label in router.labels]
            order = sorted(range(len(probs)), key=probs.__getitem__, reverse=True)
            return router._confidence("Check groceries", probs, order)

        same_app = confidence(grocery_list_read=0.7, meal_plan_read=0.3)
        self.assertGreater(same_app, confidence(grocery_list_read=0.7, workout_history=0.3))
        self.assertGreater(same_app, confidence(grocery_list_read=0.51, meal_plan_read=0.49))
        self.assertGreater(
            confidence(grocery_list_read=0.6, meal_plan_read=0.2, workout_history=0.2),
            confidence(grocery_list_read=0.6, meal_plan_read=0.2, workout_history=0.1, shoe_mileage=0.1),
        )

    def test_cli_writes_clean_scorecard_and_lab_recipe_validates(self):
        self.assertIn("ask_architecture_ablation", lab_recipes.RECIPES)
        self.assertTrue(lab_recipes.recipe_version("ask_architecture_ablation"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ablation"
            stdout = StringIO()
            with redirect_stdout(stdout):
                card = router_ablation.main(["--out", str(out)])
            report = json.loads((out / "ablation.json").read_text())
            self.assertEqual(card, report["scorecard"])
            self.assertEqual(card, json.loads((out / "scorecard.json").read_text()))
            self.assertIn("upper bound", stdout.getvalue())
            self.assertIn("Expected -> predicted", stdout.getvalue())
            cleaned = lab_scoring.clean_scorecard(card, "ask_architecture_ablation")
            # The Lab server has a separate allowlist. Both new rows are
            # available locally in the CLI and its two JSON artifacts.
            self.assertEqual(
                {"text_tfidf", "text_bm25_char", "trained_fast_router", "cascade_10", "cascade_20"},
                set(cleaned.keys()),
            )
            self.assertEqual(set(cleaned) | {"calibrated_fast_router", "calibrated_cascade_15"}, set(card))
            baseline = report["breakdown"]["trained_fast_router"]
            calibrated = report["breakdown"]["calibrated_fast_router"]
            self.assertLess(calibrated["overall"]["unwanted_read_rate"], baseline["overall"]["unwanted_read_rate"])
            self.assertEqual(0, calibrated["overall"]["unwanted_write_rate"])
            for group in ("overall", "ambiguous_clarify", "multi_intent"):
                for metric in ("first", "args"):
                    self.assertGreater(calibrated[group][metric], baseline[group][metric], (group, metric))
            common = {"first", "args", "cases", "invalid", "unwanted_read_rate", "unwanted_write_rate"}
            single = {"top3", "clarify_precision", "clarify_recall", "p50_ms", "p95_ms"}
            for name, metrics in card.items():
                cascade = "cascade_" in name
                self.assertEqual(common | ({"escalation_rate"} if cascade else single), set(metrics))
                groups = report["breakdown"][name]
                self.assertEqual({"overall", "standard", "keyword_trap", "ambiguous_clarify", "multi_intent"},
                                 set(groups))
                overall = groups.pop("overall")
                self.assertEqual(report["splits"]["blind"], groups["standard"]["cases"])
                self.assertEqual(report["splits"]["blind"] + report["splits"]["hard_cases"], metrics["cases"])
                self.assertEqual(sum(g["cases"] for g in groups.values()), metrics["cases"])
                for key in ("args", "first"):
                    self.assertEqual(metrics[key], overall[key])
                    weighted = sum(g["cases"] * g[key] for g in groups.values()) / metrics["cases"]
                    self.assertAlmostEqual(metrics[key], weighted, delta=1e-6)
                for category, group in groups.items():
                    self.assertIn(category, stdout.getvalue())
                    self.assertEqual(round((1 - group["first"]) * group["cases"]),
                                     sum(c["count"] for c in group["confusions"]))
                    if cascade:
                        self.assertEqual(round(group["escalated"] / group["cases"], 6), group["escalation_rate"])
                if cascade:
                    count = round(metrics["cases"] * int(name.rsplit("_", 1)[1]) / 100)
                    self.assertEqual(count, sum(g["escalated"] for g in groups.values()))
                    self.assertEqual(count, overall["escalated"])
                    self.assertEqual(round(count / metrics["cases"], 6), metrics["escalation_rate"])
                    self.assertIn(f"{count}/{metrics['cases']}", stdout.getvalue())

    @patch.object(models, "Local")
    def test_kiwi_and_cascades_score_actual_specialist_answers_offline(self, local):
        local.return_value.predict.return_value = (models.ask(invalid=True), 0)
        result = router_ablation.run_ablation(a_url="http://127.0.0.1:1234/v1", a_model="test")
        for name in ("kiwi_only", "kiwi_topk"):
            self.assertEqual(0, result["scorecard"][name]["top3"])
            for group in result["breakdown"][name].values():
                self.assertEqual(1, group["invalid"])
                self.assertEqual(0, group["args"])
        for name in ("cascade_10", "cascade_20", "calibrated_cascade_15"):
            for group in result["breakdown"][name].values():
                self.assertEqual(group["escalation_rate"], group["invalid"])
                self.assertEqual(group["escalated"], sum(c["count"] for c in group["confusions"]
                                                         if c["predicted"] == "invalid"))

    def test_global_budget_can_go_to_one_group_and_wrong_args_are_not_tool_confusions(self):
        rows = [router_ablation._row("recipe_search", f"Find recipes for {food}", food)
                for food in ("rice", "pasta", "oats", "corn")]

        def predict(row):
            confidence = 0.9 if row["args"]["dish"] in ("rice", "pasta") else 0.1
            return models.Result(["recipe_search"], {"dish": "beans"}), confidence, ["recipe_search"]

        _, decisions = router_ablation.evaluate_router(rows, predict)
        final = router_ablation._cascade_decisions(rows, decisions, 50, None)
        groups = router_ablation._breakdown(["standard"] * 2 + ["keyword_trap"] * 2, final)
        self.assertEqual(0, groups["standard"]["escalated"])
        self.assertEqual(2, groups["keyword_trap"]["escalated"])
        self.assertEqual(1, groups["overall"]["first"])
        self.assertEqual(0.5, groups["overall"]["args"])
        self.assertEqual([], groups["overall"]["confusions"])


if __name__ == "__main__":
    unittest.main()
