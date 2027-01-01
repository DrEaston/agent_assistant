"""Tiny synthetic fixtures. No private files, database, model or service needed."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core import ask_labels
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
        self.assertEqual(pc.READS, ask_labels.READS)
        self.assertEqual({k: set(v[1]["properties"]) for k, v in self.catalog.items()}, ask_labels.FIELDS)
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

    def test_all_apps_logged_reads_and_only_clear_followups(self):
        db = self.root / "turns.db"
        conn = sqlite3.connect(db)
        conn.executescript("""
          CREATE TABLE ask_threads(id, user_id, deleted);
          INSERT INTO ask_threads VALUES ('a',1,0),('b',1,0),('gone',1,1);
          CREATE TABLE ask_thread_messages(id INTEGER PRIMARY KEY, thread_id, user_id, role, text, metadata);
          CREATE TABLE dieter_conversations(user_id, said, reply, error, tool_calls_json);
        """)

        def message(text, calls=None, tid="a", owner=1, reply="Here you go."):
            conn.execute("INSERT INTO ask_thread_messages VALUES(NULL,?,?, 'user',?, '{}')", (tid, owner, text))
            if calls is not None:
                conn.execute("INSERT INTO ask_thread_messages VALUES(NULL,?,?, 'assistant',?,?)",
                             (tid, owner, reply, json.dumps({"tool_calls": calls})))

        reads = [
            ("that soup with leeks ... got any?", "kitchen_search_recipes", {"query": "leeks"}),
            ("whatever happened to the sky project", "assistant_search_projects",
             {"query": "sky", "include_archived": True}),
            ("how aerobic were my last few weeks?", "trainer_aerobic_history", {"weeks": 3}),
            ("any studio hiccups?", "studio_recent_errors", {}),
            ("pull the picture up sans image", "media_get", {"media_id": "m-1", "show_image": False}),
            ("how many, grouped by type?", "logbook_summarize", {"table_id": "t1", "group_by": "type"}),
        ]
        for prompt, tool, args in reads:
            message(prompt, [dict(tool=tool, args=args)])
        read = dict(tool="media_list", args={})
        message("remove that picture", [], reply="Which photo should I remove?")
        message("show that table", [], reply="Which table do you mean?")
        message("delete it please", [], reply="Which project do you mean?")
        message("delete that picture", [], reply="Which table do you mean?")
        message("Open report 77", [read, read])
        message("Open report 78", [dict(tool="studio_get_report", args={"report_id": True})])
        message("Open report 79", [dict(tool="save_change", args={})])
        message("Open report 80", [dict(tool="logbook_find", args={"query": "token hidden"})])
        message("delete the report", [], reply="Done. Anything else?")
        message("weather forecast", [], reply="Which town?")
        message("show that project", [], reply="Here you go.")
        message("one or the other", [read])
        message(" ONE or the other ", [dict(tool="logbook_find", args={})])
        message("wrong owner", [read], owner=2)
        message("deleted", [read], tid="gone")
        message("unanswered")
        message("other thread", [read], tid="b")
        message("second user turn", [read])
        conn.executemany("INSERT INTO dieter_conversations VALUES(1,?,?,?,?)", [
            ("old question", "never export this", "", None),
            ("(private: restricted memories were unlocked; not saved)", "", "", None),
            ("bad", "failed", "error", None),
            ("my saved photos pls", "answer", "", json.dumps([read])),
            ("Open report 81", "answer", "", "null"),
            ("Open report 82", "answer", "", "{")])
        conn.commit()
        conn.close()
        candidates = []
        result = pc.extend(self.edition, pc.questions(db, 1), candidates)
        local = {r["prompt"]: (s, r) for s, rows in result.items() for r in rows if r.get("local")}
        self.assertEqual(len(local), len(reads) + 6)
        self.assertEqual(local["delete it please"][1]["app"], "assistant")
        for prompt, tool, args in reads:
            split, row = local[prompt]
            self.assertEqual((row["expected"], row["args"]), (tool, args))
            self.assertEqual(split == "unseen", tool.startswith("logbook_"))
        self.assertEqual(local["show that table"][0], "unseen")
        self.assertEqual(local["remove that picture"][1]["expected"], "clarify")
        self.assertEqual(local["my saved photos pls"][1]["expected"], "media_list")
        self.assertEqual(local["second user turn"][1]["expected"], "media_list")
        self.assertIn("other thread", local)
        self.assertEqual({r["prompt"] for r in candidates}, {
            "old question", "unanswered", "one or the other", "delete the report", "weather forecast",
            "show that project", "delete that picture", *(f"Open report {i}" for i in range(77, 83))})
        self.assertNotIn("never export", json.dumps(candidates))
        self.assertEqual(result["train"], self.edition["train"])
        self.assertFalse(result.data["archive"])

    def test_import_rejects_invalid_or_overlapping_labels_before_writing(self):
        path = self.root / "labels.json"
        row = dict(prompt="which version is current", app="logbook", expected="logbook_get", args={"table_id": "t5"})
        for change in (dict(prompt="  READ recipe 1"), dict(prompt=""), dict(app="studio"),
                       dict(expected="logbook_propose_create"), dict(expected="clarify"),
                       dict(args={"table_id": ["nested"]}), dict(args={"table_id": "a", "token": "x"}),
                       dict(args={"table_id": "secret"}), dict(local=True), dict(split="train"),
                       dict(archive=True), dict(prompt=None)):
            path.write_text(json.dumps([dict(row, **change)]))
            with self.subTest(change=change), self.assertRaises(ValueError):
                pc.import_labeled(self.edition, path)
        path.write_text(json.dumps([row, row]))
        with self.assertRaises(ValueError):
            pc.import_labeled(self.edition, path)
        path.write_text('[{"app":"kitchen","app":"studio","prompt":"erase it","expected":"clarify","args":{}}]')
        with self.assertRaises(ValueError):
            pc.import_labeled(self.edition, path)
        with self.assertRaises(ValueError):
            pc.import_labeled(self.edition, Path(__file__).parent / "private.json")

    def test_private_cli_roundtrip_and_notebook_counts(self):
        data = copy.deepcopy(self.edition.data)
        for split, rows in data["splits"].items():
            for i in range(300 if split == "train" else 100):
                rows.append(dict(app=rows[-1]["app"], expected="clarify", args={}, prompt=f"{split} fixture {i}"))
        source, auto, final = [self.root / (name + ".kiwi") for name in ("source", "auto", "final")]
        labels, db = self.root / "questions.json", self.root / "ask.db"
        pc.write(source, pc.validate(data))
        conn = sqlite3.connect(db)
        conn.executescript("""
          CREATE TABLE dieter_conversations(user_id, said, error);
          INSERT INTO dieter_conversations VALUES (1,'Open report 7',''),(1,'the river table please',''),
              (1,'get rid of the old workout',''),(2,'another person','');
        """)
        conn.close()
        pc.main([str(source), str(auto), "--database", str(db), "--owner", "1", "--export-candidates", str(labels)])
        rows = json.loads(labels.read_text())
        self.assertEqual(len(rows), 2)
        for r in rows:
            if "river" in r["prompt"]:
                r.update(app="logbook", expected="logbook_find", args={"query": "river"})
            else:
                r.update(app="trainer", expected="clarify")
        labels.write_text(json.dumps(rows))
        pc.main([str(auto), str(final), "--import-labeled", str(labels)])
        edition = pc.read(final)
        self.assertFalse(edition.data["archive"])
        self.assertEqual(edition["train"], pc.read(source)["train"])
        self.assertEqual(edition["unseen"][-1]["prompt"], "the river table please")
        out = self.root / "offline"
        sweep_hybrid.main(["--cases", str(final), "--out", str(out), "--offline"])
        card = json.loads((out / "scorecard.json").read_text())
        self.assertEqual(sum(r["local_questions"] for r in card.values()), 3)
        self.assertFalse((out / "synthetic.kiwi").exists())
        self.assertNotIn("river", (out / "scorecard.json").read_text())
        comp = dict(recipe="ask_hybrid_sweep", rows=[dict(model=s, metrics=m) for s, m in card.items()])
        lines, _ = lab_notebooks._interpret_and_recommend("ask", [comp], [])
        self.assertIn("local Ask questions", " ".join(lines))
