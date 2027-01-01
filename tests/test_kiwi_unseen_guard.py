"""Synthetic, offline checks of the guarded router and its Lab export."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.chat import lab_notebooks, lab_recipes, lab_scoring
from core.chat.lab_store import LabStore
from scripts import lab_runner
from scripts.ask_deeter_bakeoff import cases, kiwi_cascade, kiwi_unseen_guard as guard, models
from scripts.ask_deeter_bakeoff import private_cases, sweep_hybrid as hybrid
from tests.test_lab import FakeDb


RID = "ask_unseen_guard"
METRICS = {"args", "invalid", "unwanted_read_rate", "unwanted_write_rate", "pair_accuracy",
           "escalation_rate", "p50_ms"}


class GuardTests(unittest.TestCase):
    def setUp(self):
        shape = dict(required=["id"], properties=dict(id=dict(type="integer", minimum=1),
                                                     active=dict(type="boolean"), title=dict(type="string")))
        self.stage = Mock(catalog={"lookup": ("demo", shape, "Find reports"),
                                   "delete_record": ("demo", None, "Remove record"),
                                   "clarify": cases.TOOLS["clarify"]})
        self.specialist = Mock()
        self.route = kiwi_cascade.cascade(self.stage, self.specialist, (.6, .1, .8))
        self.row = dict(prompt="Find reports", allowed=True)

    def test_both_paths_check_the_active_schema_and_clear_rejected_proposals(self):
        for tool, args in (("recipe_search", {"dish": "rice"}), ("lookup", {}), ("lookup", {"id": 0}),
                           ("lookup", {"id": True}), ("lookup", {"id": "1"}), ("lookup", {"id": 1, "x": 2}),
                           ("lookup", {"id": 1, "title": 1}), ("lookup", {"id": 1, "active": 1}),
                           ("delete_record", {})):
            result = models.Result([tool], args)
            for fast in (True, False):
                with self.subTest(tool=tool, args=args, fast=fast):
                    self.stage.score.return_value = result, float(fast), .5
                    self.specialist.predict.return_value = result, 1
                    actual, ms = self.route(self.row)
                    self.assertEqual(actual, models.Result(["clarify"], {}, escalated=not fast))
                    self.assertEqual(ms is None, fast)
        bad, confidence = models.proposal({"choice": {"tool": "delete_record"}}, self.stage.catalog)
        self.specialist.predict.return_value = bad, confidence
        rows = [dict(self.row, expected="clarify", args={})]
        stats = hybrid.evaluate(rows, self.route)
        self.assertEqual((stats["invalid"], stats["unwanted_read_rate"], stats["unwanted_write_rate"]), (0, 0, 0))
        self.assertEqual(stats["escalation_rate"], 1)
        raw = kiwi_cascade.cascade(self.stage, self.specialist, (.6, .1, .8), raw=True)
        self.assertEqual(hybrid.evaluate(rows, raw)["unwanted_write_rate"], 1)

    def test_permissions_confidence_and_catalog_support(self):
        for row in (dict(self.row, allowed=False), dict(self.row, allowed=1), dict(prompt="Delete reports")):
            self.assertEqual(self.route(row), (models.ask(), None))
        self.stage.score.assert_not_called()
        self.specialist.predict.assert_not_called()
        result = models.Result(["lookup"], {"id": 1, "active": False})
        self.stage.score.return_value = models.ask(), 0, 0
        route = guard.guarded(self.stage, self.specialist, (.6, .1, .8), .2)
        for confidence in (.79, float("nan"), 2, True):
            self.specialist.predict.return_value = result, confidence
            self.assertEqual(route(self.row)[0].ranked, ["clarify"])
        self.specialist.predict.return_value = result, 1
        self.assertEqual(route(self.row)[0].args, result.args)
        self.assertEqual(route(dict(prompt="Unrelated request"))[0].ranked, ["clarify"])
        self.stage.score.return_value = result, 1, .5
        self.assertEqual(route(dict(prompt="Unrelated request"))[0], models.ask())

    def test_development_calibration_rejects_uncertain_calls_but_retains_supported_calls(self):
        specialist = Mock()
        specialist.predict.side_effect = lambda prompt, catalog, raw: (
            models.Result(["workout_history"], {}), .98 if "recent" in prompt else .65)
        dev = list(cases.examples([("workout_history", "recent training history", None),
                                   ("clarify", "training history", None)]))
        cuts, minimum = guard.calibrate(dev, specialist, cases.TOOLS, (1., 1., .5))
        self.assertGreater(cuts[2], .65)
        self.assertEqual(specialist.predict.call_count, 2)
        route = guard.guarded(hybrid.FastStage(cases.TOOLS), specialist, cuts, minimum)
        self.assertEqual(hybrid.evaluate(dev, route)["args"], 1)

    def test_masked_training_only_uses_train_and_changes_missing_targets_to_clarify(self):
        train = cases.frozen_splits()["train"]
        units = list(guard.masked_units(train, cases.TOOLS))
        normal = list(guard.qlora.units(train, 1, cases.TOOLS))
        self.assertEqual(normal, units[:len(normal)])
        missing = units[len(normal):]
        positives = {cases.request(row): row for row in train if row["expected"] != "clarify"}
        self.assertEqual(len(missing), len(positives))
        for [(chat, target)] in missing:
            row = positives.pop(chat[1]["content"])
            for name, (app, _, _) in cases.TOOLS.items():
                self.assertEqual(name in chat[0]["content"], app != row["app"] or name == "clarify")
            self.assertEqual(json.loads(target)["choice"], {"tool": "clarify", "args": {}})
        self.assertFalse(positives)

    def test_fixed_recipe_on_frozen_edition_reports_only_numbers_and_never_promotes(self):
        self.assertEqual(len(lab_recipes.KIWI), 4)
        self.assertTrue(all(RID not in campaign["steps"] for campaign in lab_recipes.CAMPAIGNS.values()))
        self.assertEqual(lab_recipes.recipe(RID)["label"], "Run Kiwi Unseen Guard")
        source = {}
        for split, tool, pattern, args in (
                ("train", "kitchen_get_recipe", "Read recipe {recipe_id}", {"recipe_id": 1}),
                ("dev", "studio_get_report", "Show report {report_id}", {"report_id": 2}),
                ("blind", "studio_get_report", "Find report {report_id}", {"report_id": 3}),
                ("unseen", "logbook_get", "Find table {table_id}", {"table_id": "t4"})):
            source[split] = dict(writer="Codex" if split == "train" else "Qwen3-8B",
                                 requests=[dict(tool=tool, pattern=pattern, values=[args], paired=True)])
        edition = private_cases.generate(source, private_cases.connector_catalog())
        specialist = Mock()
        specialist.predict.return_value = models.Result(["clarify"], {}, invalid=True, proposed="lookup"), 0
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "edition.kiwi", Path(tmp) / "out"
            private_cases.write(path, edition)
            argv = lab_recipes.build_argv(RID, python="python", base=tmp, cases=str(path), out=str(out))
            self.assertEqual(argv[1:6], ["-E", "-s", "-B", "-m", guard.__name__])
            with patch.object(kiwi_cascade, "latest_adapter", return_value=Path(tmp)), patch.object(
                    kiwi_cascade, "load_specialist", return_value=specialist), patch.object(
                    guard.qlora, "train") as train, patch.object(
                    guard, "masked_units", wraps=guard.masked_units) as units, patch.object(
                    hybrid, "evaluate", wraps=hybrid.evaluate) as evaluate:
                guard.main(argv[6:])
            units.assert_called_once_with(edition["train"], edition.catalog("train"))
            train.assert_called_once()
            self.assertNotIn("logbook_", str(train.call_args.args[1]))
            evaluated = [call.args[0] for call in evaluate.call_args_list]
            for split in ("blind", "unseen"):
                self.assertEqual(evaluated.count(edition[split]), 3)
            self.assertTrue(all(rows in (edition["dev"], edition["blind"], edition["unseen"]) for rows in evaluated))
            raw = json.loads((out / "scorecard.json").read_text())
            card = lab_runner.read_scorecard(out, "", RID)
            self.assertEqual(card, raw)
            self.assertEqual(set(card), set(lab_scoring.sections(RID)))
            self.assertTrue(all(METRICS <= row.keys() for row in card.values()))
            self.assertTrue(all(type(v) is float for row in card.values() for v in row.values()))
            self.assertFalse((out / "champion.json").exists())
        self.assertEqual(card["Guard unseen"]["invalid"], 0)
        self.assertIsNone(lab_scoring.champion(RID, "fixture", card, None))
        db = FakeDb()
        self.addCleanup(db.conn.close)
        store = LabStore(db, cooldown_seconds=0)
        run = store.request_run(1, RID)
        card["Masked unseen"].update(args=1, prompt="private")
        card["Guard dev"]["args"] = .4
        store.report(1, dict(run=run, state="completed", scorecard=card | {"private": {"args": 1}}))
        book = lab_notebooks.LabNotebookStore(db).sync_family(1, "ask")
        detail = lab_notebooks.build_test_detail(book["payload"], RID)
        self.assertEqual(detail["best_score"]["value"], .4)
        self.assertFalse(book["payload"]["champions"])
        comparison = detail["comparison"]
        self.assertNotIn("private", str(comparison))
        self.assertTrue(METRICS <= {col["key"] for col in comparison["columns"]})
        self.assertEqual(len(comparison["rows"]), 9)
