"""GPU-free coverage for the standalone Hybrid + QLoRA Lab recipe."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.chat import lab_notebooks, lab_recipes, lab_scoring
from core.chat.lab_store import LabStore
from scripts import lab_runner
from scripts.ask_deeter_bakeoff import cases, kiwi_cascade, models, sweep_hybrid, train_qlora_router
from tests.test_lab import FakeDb


RID = "ask_kiwi_cascade"
METRICS = {"args", "unwanted_read_rate", "unwanted_write_rate", "escalation_rate", "p50_ms", "p95_ms"}


class KiwiCascadeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.base = self.state / "base"
        self.base.mkdir()
        self.out = self.state / "dieter-lab-current" / "out"
        self.argv = lab_recipes.build_argv(RID, python=sys.executable, base=str(self.base), out=str(self.out))

    def sweep(self, name, through=12):
        def train(job, examples):
            (job.out / "adapter_model.safetensors").write_bytes(b"fixture")
            (job.out / "adapter_config.json").write_text("{}")
            # Blind favors a different adapter. The best dev accuracy also
            # loses if it comes with unsafe reads.
            return {split: dict(first=1, args=float((split == "dev") == (job.rank == 16)),
                                invalid=0, escalation_rate=0, unwanted_write_rate=0,
                                unwanted_read_rate=float(job.clarify_weight == 1))
                    for split in ("dev", "blind", "unseen")}

        root = self.state / ("dieter-lab-" + name)
        with patch.object(train_qlora_router, "train", side_effect=train):
            train_qlora_router.main(["--sweep", "--base", str(self.base), "--out", str(root / "out"),
                                     "--through", str(through)])
        (root / "exit.json").write_text("0")
        return root

    def test_fixed_standalone_recipe_through_numeric_export(self):
        self.assertTrue(lab_recipes.recipe(RID)["gpu"])
        self.assertEqual(self.argv[1:6], ["-E", "-s", "-B", "-m", kiwi_cascade.__name__])
        for campaign in lab_recipes.CAMPAIGNS.values():
            self.assertNotIn(RID, campaign["steps"])
        with self.assertRaises(ValueError):
            lab_recipes.build_argv(RID, python=sys.executable, out=str(self.out))
        older = self.sweep("old")
        os.utime(older / "exit.json", (1000, 1000))
        current = self.sweep("good")
        self.sweep("partial", 2)
        failed = self.sweep("failed")
        (failed / "exit.json").write_text("1")
        # A stale champion pointer must never select an arbitrary path.
        (current / "out/champion.json").write_text('{"checkpoint":"../private"}')
        specialist = Mock()
        specialist.predict.return_value = (models.ask(), 1)
        splits = cases.frozen_splits()
        with patch.object(kiwi_cascade, "load_specialist", return_value=specialist) as load, patch.object(
                sweep_hybrid, "evaluate", wraps=sweep_hybrid.evaluate) as evaluate:
            kiwi_cascade.main(self.argv[6:])
        load.assert_called_once()
        self.assertEqual(load.call_args.args[1], current / "out/adapter-08")
        evaluated = [call.args[0] for call in evaluate.call_args_list]
        self.assertTrue(all(rows == splits["dev"] for rows in evaluated[:-2]))
        self.assertEqual(evaluated[-2:], [splits["blind"], splits["unseen"]])
        # One specialist call during calibration and a fresh timed dev call.
        prompts = [c.args[0] for c in specialist.predict.call_args_list]
        self.assertEqual(prompts.count("Which one?"), 2)
        self.assertFalse(any("permission denied" in p or "Delete" in p for p in prompts))
        card = lab_runner.read_scorecard(self.out, "", RID)
        self.assertEqual(set(card), {"dev", "blind", "unseen"})
        self.assertEqual(card, lab_scoring.clean_scorecard(card, RID))
        for row in card.values():
            self.assertTrue(METRICS <= row.keys())
            self.assertLessEqual(row["p50_ms"], row["p95_ms"])
            self.assertTrue(all(isinstance(v, float) for v in row.values()))
        self.assertTrue(0 < card["dev"]["escalation_rate"] < 1)
        self.assertEqual(card["unseen"]["unwanted_read_rate"], 0)

    def test_no_fallback_to_an_untrained_or_incompatible_model(self):
        with patch.object(kiwi_cascade, "load_specialist") as load:
            with self.assertRaisesRegex(ValueError, "Complete"):
                kiwi_cascade.main(self.argv[6:])
            root = self.sweep("finished")
            (root / "out/adapter-08/adapter_model.safetensors").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                kiwi_cascade.main(self.argv[6:])
            (self.base / "config.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "settings changed"):
                kiwi_cascade.main(self.argv[6:])
            load.assert_not_called()
        self.assertFalse((self.out / "scorecard.json").exists())

    def test_safety_before_accuracy_and_no_repeated_dev_inference(self):
        stage = Mock(catalog=cases.TOOLS)
        stage.score.return_value = (models.ask(), .5, .3)
        specialist = Mock()
        specialist.predict.return_value = (models.Result(["workout_history"], {}), 1)
        dev = list(cases.examples([("workout_history", "Previous runs", None),
                                   ("workout_history", "Earlier runs", None),
                                   ("clarify", "More?", None)]))
        with patch.object(sweep_hybrid, "FastStage", return_value=stage):
            cuts = kiwi_cascade.calibrate(dev, specialist)
        self.assertEqual(specialist.predict.call_count, len(dev))
        self.assertEqual(cuts[0], .45)
        stage.catalog = sweep_hybrid.catalog_for("unseen")
        route = kiwi_cascade.cascade(stage, specialist, (.75, .2, .9))
        row = next(cases.permission_pairs("library_search", ["Fixture"]))
        route(row)
        self.assertIn("library_search", specialist.predict.call_args.args[1])

    def test_notebook_shows_three_comparisons_with_dev_only_selection(self):
        db = FakeDb()
        self.addCleanup(db.conn.close)
        store = LabStore(db, cooldown_seconds=0)
        row = dict(args=.6, invalid=0, unwanted_read_rate=0, unwanted_write_rate=0,
                   escalation_rate=.1, p50_ms=.2, p95_ms=123)
        for rid in ("ask_hybrid_sweep", "ask_qlora_sweep", RID):
            run = store.request_run(1, rid)
            card = {"dev": row, "blind": dict(row, args=1, private="prompt"), "unseen": row}
            store.report(1, dict(run=run, state="completed", scorecard=card))
        book = lab_notebooks.LabNotebookStore(db).sync_family(1, "ask")
        payload = book["payload"]
        comparisons = {c["recipe"]: c for c in payload["comparisons"]}
        self.assertEqual(set(comparisons), set(lab_scoring.KIWI_SPLIT_RECIPES))
        self.assertTrue(METRICS <= {col["key"] for col in comparisons[RID]["columns"]})
        detail = lab_notebooks.build_test_detail(payload, RID)
        self.assertEqual(detail["best_score"]["value"], .6)
        self.assertEqual(detail["best_score"]["model"], "dev")
        self.assertNotIn("private", str(comparisons))
