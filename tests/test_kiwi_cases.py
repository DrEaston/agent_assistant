"""Tiny synthetic fixtures. No private files, database, model or service needed."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.chat import lab_notebooks, lab_scoring
from scripts import lab_backup
from scripts.ask_deeter_bakeoff import cases, models, private_cases as pc, sweep_hybrid, train_qlora_router


class PrivateCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = pc.connector_catalog()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "edition.kiwi"
        specs = [
            dict(tool="kitchen_get_recipe", pattern="Read recipe {recipe_id}",
                 values=[dict(recipe_id=1)], paired=True),
            dict(tool="studio_get_report", pattern="Open report {report_id}", values=[dict(report_id=2)]),
            dict(tool="clarify", app="media", pattern="Rename that picture"),
            dict(tool="logbook_get", pattern="Versions of table {table_id}", values=[dict(table_id="t4")]),
        ]
        self.source = {s: dict(writer="Codex" if s == "train" else "Qwen3-8B", requests=[r])
                       for s, r in zip(pc.SPLITS, specs)}
        self.edition = pc.generate(self.source, self.catalog, archive=True)
        pc.write(self.path, self.edition)

    def test_real_schemas_and_context(self):
        splits = cases.frozen_splits(self.path)
        self.assertEqual(splits, self.edition)
        self.assertEqual(len(splits["train"]), 2)
        self.assertEqual(splits["train"][1]["expected"], "clarify")
        self.assertTrue(cases.valid("media_get", {"media_id": "a", "show_image": False}, self.catalog))
        for name, args in (("media_get", {}), ("media_get", {"media_id": 3}),
                           ("studio_get_report", {"report_id": True}),
                           ("studio_recent_errors", {"limit": 201}),
                           ("media_list", {"show": "other"}), ("media_list", {"extra": 1})):
            self.assertFalse(cases.valid(name, args, self.catalog))
        for split in pc.SPLITS:
            catalog = sweep_hybrid.catalog_for(split, splits)
            self.assertEqual("logbook_find" in catalog, split == "unseen")
            models.schema(catalog)
            sweep_hybrid.FastStage(catalog).score(splits[split][0])
        units = list(train_qlora_router.units(splits["train"], 1, splits.catalog("train")))
        self.assertEqual(len(units[0]), 2)
        context = units[0][0][0][0]["content"]
        self.assertNotIn("logbook_", context)
        self.assertIn("recipe_id:integer", context)

    def test_freeze_overlap_family_and_permissions(self):
        for split, index, change in (
            ("dev", 0, {"prompt": "  READ   recipe １ "}),
            ("blind", 0, {"prompt": "Read permission denied. Read recipe 1"}),
            ("train", 0, {"app": "logbook", "expected": "logbook_get", "args": {"table_id": "a"}}),
            ("unseen", 0, {"app": "media", "expected": "media_list", "args": {}}),
            ("train", 1, {"allowed": True}), ("dev", 0, {"local": True}),
            ("train", 0, {"args": {"recipe_id": "1"}})):
            data = copy.deepcopy(self.edition.data)
            data["splits"][split][index].update(change)
            with self.subTest(split=split, change=change), self.assertRaises(ValueError):
                pc.validate(data)
        self.source["blind"]["writer"] = "Codex"
        with self.assertRaises(ValueError):
            pc.generate(self.source, self.catalog)
        with self.assertRaises(ValueError):
            cases.frozen_splits(self.path, blind=self.path)
        with self.assertRaises(FileExistsError):
            pc.write(self.path, self.edition)
        self.path.write_text(self.path.read_text().replace("Open report", "Other text"))
        with self.assertRaises(ValueError):
            pc.read(self.path)

    def test_numeric_notebook_and_opt_in_archive(self):
        out = self.root / "out"
        sweep_hybrid.main(["--cases", str(self.path), "--out", str(out), "--offline"])
        raw = (out / "scorecard.json").read_text()
        self.assertNotIn("Open report", raw)
        rid = "ask_hybrid_sweep"
        card = lab_scoring.clean_scorecard(json.loads(raw), rid)
        comp = dict(recipe=rid, rows=[dict(model=s, metrics=m) for s, m in card.items()])
        lines, _ = lab_notebooks._interpret_and_recommend("ask", [comp], [])
        self.assertIn("training 2 (Codex), dev 1 (Qwen3-8B), blind 1 (Qwen3-8B), unseen 1 (Qwen3-8B)",
                      " ".join(lines))
        manifest = dict(recipe=rid, run="a" * 16, state="completed")
        with patch.dict(os.environ, DIETER_KIWI_CASES=str(self.path)):
            self.assertIn("synthetic.kiwi", dict(lab_backup.outputs(self.root, manifest)))
        with patch.dict(os.environ, DIETER_KIWI_CASES=""), self.assertRaises(lab_backup.Pause):
            list(lab_backup.outputs(self.root, manifest))

    def test_local_additions_are_owner_scoped_evaluation_only_and_never_archived(self):
        db = self.root / "local.db"
        conn = sqlite3.connect(db)
        conn.executescript("""
          CREATE TABLE dieter_conversations(user_id, said, error);
          INSERT INTO dieter_conversations VALUES (1,'Open report 5',''),(2,'Open report 6','');
          CREATE TABLE ask_thread_messages(user_id,role,text);
          INSERT INTO ask_thread_messages VALUES (1,'assistant','Open report 7'),(1,'user','Open report 8'),
            (1,'user','Open report 5'),(1,'user','unknown'),(1,'user','Open report 2');
        """)
        conn.close()
        updated = pc.extend(self.edition, pc.questions(db, 1))
        self.assertEqual(updated["train"], self.edition["train"])
        self.assertEqual({r["args"]["report_id"] for rows in updated.values() for r in rows if r.get("local")},
                         {5, 8})
        self.assertFalse(updated.data["archive"])
        updated.report({"dev": {}}, self.root)
        self.assertFalse((self.root / "synthetic.kiwi").exists())
        self.assertEqual(pc.read(self.path), self.edition)
