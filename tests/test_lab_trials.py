"""Synthetic trial exports, acknowledgements and replay after disconnect."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from core.chat import lab_trials as trials
from core.chat.lab_notebooks import LabNotebookStore
from core.chat.lab_store import LabStore
from scripts.lab_evidence import collect, read
from scripts.lab_runner import LabRunner
from scripts.research_artifacts import write_json
from tests.test_lab import FakeDb


class Trials(TestCase):
    def setUp(self):
        self.db = FakeDb()
        self.addCleanup(self.db.conn.close)
        self.lab = LabStore(self.db)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rid = "ask_qlora_sweep"
        self.run = self.lab.request_run(1, self.rid)
        self.card = {group: {"args": .5} for group in trials.SPLITS}

    def adapters(self, out):
        for i in range(12):
            data = dict(checkpoint=f"adapter-{i:02d}", run_id="local", scores=self.card,
                        config=dict(rank=8 if i < 6 else 16, arm=trials.ARMS[i%2], examples=20,
                                    clarify_weight=(1, 3, 5)[i//2%3], path="private"))
            write_json(out / data["checkpoint"] / "result.json", data)
        write_json(out / "champion.json", data)

    def test_durable_and_independent(self):
        def boot():
            return LabRunner(state_dir=self.root, popen=Mock(), probe=lambda: dict(vram=24000, apps=0))
        runner = boot()
        runner.base = str(self.root)
        runner.step({"start": {"run": self.run, "recipe": self.rid}})
        out = runner.run["out"]
        self.adapters(out)
        runner._finish("completed", scorecard=self.card)
        terminal = runner.take()[0]
        self.lab.report(1, terminal)
        runner.step({"ack": self.run})
        self.assertEqual(self.run, read(out.parent / "lab-manifest.json")["run"])
        self.assertEqual({}, read(self.root / "current.json"))
        for i in range(5):
            runner = boot()
            batch = runner.take()[0]["trials"]
            self.assertNotIn("private", str(batch))
            self.assertEqual(i*8, batch["offset"])
            self.assertIsNone(self.lab.receive_trials(2, batch))
            ack = self.lab.receive_trials(1, batch)
            self.assertTrue(ack)
            self.assertEqual(batch, boot().take()[0]["trials"])
            self.assertEqual(ack, self.lab.receive_trials(1, batch))
            runner.step({"trial_ack": ack})
            book = LabNotebookStore(self.db).current(1, "ask")["payload"]
            self.assertEqual(1, len(book["attempts"]))
            evidence = book["attempts"][0]["trials"]
            self.assertEqual("Partial" if i < 4 else "Complete", evidence["status"])
        self.assertEqual(12, evidence["count"])
        self.assertEqual(3, sum(row["selected"] for row in evidence["rows"]))
        runner = boot()
        notice = runner.take()[0]["backup"]
        self.assertEqual("authorization", notice["status"])
        self.assertIsNone(self.lab.receive_backup(2, notice))
        self.assertIsNone(self.lab.receive_backup(1, notice | dict(path="private")))
        runner.step({"backup_ack": self.lab.receive_backup(1, notice)})
        self.assertFalse(boot().take())
        self.assertIn("Drive authorization needed", LabNotebookStore(self.db).current(1, "ask")["content_markdown"])
        batch["rows"][0]["metrics"]["args"] = .1
        self.assertTrue(self.lab.receive_trials(1, batch).startswith("conflict-"))
        result = trials.for_run(self.db.conn, 1, self.run)
        self.assertEqual("Conflict", result["status"])
        self.assertEqual({.5}, {row["metrics"]["args"] for row in result["rows"]})

    def test_validation(self):
        self.adapters(self.root)
        rows, complete = collect(self.root, self.rid, self.card)
        self.assertTrue(complete)
        batch = dict(run=self.run, recipe=self.rid, version="a"*64, revision="", schema=1,
                     total=len(rows), offset=0, complete=complete, rows=rows[:8])
        self.assertTrue(trials.valid(batch))
        for change in (dict(version=""), dict(rows=rows[:7]), dict(revision="../private"),
                       dict(rows=[rows[0]]*8), dict(schema=True), dict(offset=-1), dict(total=5000)):
            self.assertFalse(trials.valid(batch | change))
        for change in (dict(metrics=dict(args=float("nan"))), dict(metrics=dict(args=2)),
                       dict(metrics=dict(path=1)), dict(settings=dict(arm=3)), dict(evaluation="file")):
            invalid = deepcopy(batch)
            invalid["rows"][0].update(change)
            self.assertFalse(trials.valid(invalid))
        self.lab.report(1, dict(run=self.run, state="completed", scorecard=self.card))
        self.assertIsNone(self.lab.receive_trials(1, batch))

    def test_hybrid_only_selected_has_blind_and_unseen(self):
        grid = [dict(backend="tfidf", cuts=[i/100, .2, .5], dev={"args": .5}) for i in range(60)]
        write_json(self.root / "trials.json", grid)
        write_json(self.root / "champion.json", dict(backend="tfidf", thresholds=grid[4]["cuts"]))
        rows, complete = collect(self.root, "ask_hybrid_sweep", self.card)
        self.assertTrue(complete)
        self.assertEqual(62, len(rows))
        self.assertEqual({4}, {r["ordinal"] for r in rows if r["evaluation"] != "dev"})

    def test_recordings_and_calibration(self):
        for k in (2, 4, 8, 16):
            for suffix in ("", "recording-1"):
                write_json(self.root / f"k{k}-default" / suffix / "scorecard.json",
                           {"SUPPORT": {"dff_snr_gain": .9}})
        rows, complete = collect(self.root, "calcium_context_sweep", {})
        self.assertTrue(complete)
        self.assertEqual(8, len(rows))
        self.assertEqual({0, 1}, {r["settings"]["recording"] for r in rows})
        for radius in range(2, 7):
            write_json(self.root / f"radius-{radius}" / "scorecard.json",
                       {m: {"active_cells": 4} for m in trials.BASELINES})
        rows, complete = collect(self.root, "calcium_eval_calibrate", {})
        self.assertTrue(complete)
        self.assertEqual(15, len(rows))
