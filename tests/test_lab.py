"""Studio #421: Deeter Lab allowlist, run store, check-in piggyback and Bertha's runner."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.issues.lab_summary import summarize
from core.chat import lab_recipes
from core.chat.lab_store import LabStore, Refused, clean_scorecard
from scripts import lab_runner


class FakeDb:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def connect(self):
        return self.conn

    def _commit(self):
        self.conn.commit()


class Recipes(unittest.TestCase):
    def test_only_fixed_ids_and_argv(self):
        self.assertIsNone(lab_recipes.recipe("rm -rf /"))
        self.assertIsNone(lab_recipes.recipe(None))
        for rid, spec in lab_recipes.RECIPES.items():
            for part in spec["argv"]:
                self.assertIsInstance(part, str)
            if spec["gpu"]:
                self.assertIn("20" if "calcium" in rid else "--out", spec["argv"])
            self.assertTrue(spec["timeout"] > 0)
        for rid in ("calcium_synthetic_cuda", "calcium_p4_cuda"):
            argv = lab_recipes.RECIPES[rid]["argv"]
            self.assertEqual("20", argv[argv.index("--max-vram-gb") + 1])

    def test_build_argv_uses_local_values_only(self):
        argv = lab_recipes.build_argv("calcium_p4_cuda", python="py", out="/o", p4_movie="/local/p4.npy")
        self.assertEqual("/local/p4.npy", argv[argv.index("--movie") + 1])
        with self.assertRaises(ValueError):
            lab_recipes.build_argv("calcium_p4_cuda", python="py", out="/o", p4_movie="")
        with self.assertRaises(ValueError):
            lab_recipes.build_argv("nope", python="py", out="/o")


class Store(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.store = LabStore(FakeDb(), clock=lambda: self.now)

    def page(self):
        from core import ui
        families = [{**f, "recipes": [(rid, r) for rid, r in lab_recipes.RECIPES.items()
                                     if r["family"] == f["id"]]} for f in lab_recipes.FAMILIES]
        lab = {**self.store.model_status(1), "research": {}, "paired": True, "runs": self.store.recent(1),
               "cards": self.store.latest_cards(1)}
        for family in families:
            family["summary"] = summarize(family, lab["cards"].get(family["id"], {}).get("scorecard"))
        templates = ui.templates(Path(__file__).resolve().parents[1] / "apps/issues/templates")
        return templates.get_template("studio_lab.html").render(lab=lab, families=families, runner_view=True)

    def test_calcium_winners_ignore_missing_and_prefer_preservation(self):
        family = next(f for f in lab_recipes.FAMILIES if f["id"] == "calcium")
        self.assertFalse(summarize(family, None)["highlights"])
        summary = summarize(family, {
            "one": dict(amplitude_ratio=.95, mse=.1, psnr=None, abs_peak_shift=2, spike_correlation=.7),
            "two": dict(amplitude_ratio=1.3, mse=.2, psnr=20, abs_peak_shift=0, spike_correlation=.8),
            "three": dict(amplitude_ratio=1.05, false_activity_rate=0, psnr=float("nan")),
            "four": dict(false_activity_rate=.1),
        })
        self.assertEqual(summary["winners"], {
            "amplitude_ratio": ["one", "three"], "mse": ["one"], "abs_peak_shift": ["two"],
            "psnr": ["two"], "spike_correlation": ["two"], "false_activity_rate": ["three"],
            "dff_snr_gain": [],
        })
        self.assertNotIn("psnr", summary["rows"]["one"])

    def test_latest_card_shows_tradeoffs_and_marks_all_ties(self):
        run = self.store.request_run(1, "ask_cpu_floor")
        self.store.report(1, {"run": run, "state": "completed", "scorecard": {"baseline": {"first": .123}}})
        self.now += 10
        run = self.store.request_run(1, "ask_gpu_bakeoff")
        self.store.report(1, {"run": run, "state": "completed", "scorecard": {
            "a": {"first": .9, "p50-ms": 22, "p95-ms": 34, "invalid": 0, "escalate": .4},
            "baseline": {"first": .7, "p50_ms": 11, "p95_ms": 33, "invalid": 0, "escalation_rate": .2},
        }})
        html = self.page().split("Latest scorecard:")[1].split("</table>")[0]
        self.assertIn("Best exact", html)
        self.assertIn("Fastest p50 (ms)", html)
        self.assertIn("Lowest escalation", html)
        self.assertNotIn("Best args", html)
        self.assertNotIn("0.123", html)
        self.assertEqual(2, html.count('title="Best Invalid"'))
        self.assertIn("+ 1 tied", html)
        for label, value in (("Exact", "0.9"), ("Latency ms", "11"), ("p95 ms", "33"), ("Escalation", "0.2")):
            self.assertIn(f'title="Best {label}">✓ {value}</span>', html)

    def test_page_tracks_only_models_in_this_recipe_across_checkins(self):
        self.assertIn("6 need run", self.page())
        run = self.store.request_run(1, "ask_cpu_floor")
        self.assertIn("5 need run · 1 queued", self.page())
        self.store.report(1, {"run": run, "state": "running", "stage": "bake-off", "progress": 5})
        html = self.page()
        self.assertIn('class="live-dot"', html)
        self.assertIn("bake-off · 5%", html)
        self.assertIn("5 need run · 1 running", html)
        self.store.report(1, {"run": run, "state": "completed", "scorecard": {"baseline": {"first": .7}},
                              "version": lab_recipes.recipe_version("ask_cpu_floor")})
        html = self.page()
        self.assertEqual(1, html.count("✓ Trained · Up to date"))
        self.assertIn("5 need run · 1 trained", html)
        self.assertIn("Dec 31, 1969 · 05:16 PM AZ", html)
        self.assertEqual("6 need run", self.store.model_status(2)["summary"])
        with patch.dict(lab_recipes.RECIPES["ask_cpu_floor"], timeout=999):
            self.assertIn("6 need run", self.page())
            self.assertIn("No current score", self.page())

    def test_version_requires_actual_code_and_complete_scores_even_outside_recent(self):
        rid = "ask_gpu_bakeoff"
        run = self.store.request_run(1, rid)
        self.store.report(1, {"run": run, "state": "completed", "version": lab_recipes.recipe_version(rid),
                              "scorecard": {"a": {"first": .5}, "baseline": {"first": .7}}})
        for _ in range(13):
            self.store.request_stop(1, self.store.request_run(1, "ask_cpu_floor"))
        status = self.store.model_status(1)
        self.assertEqual("completed", status["models"]["a"]["state"])
        self.assertEqual("needs", status["models"]["b"]["state"])
        self.assertEqual("stopped", status["models"]["baseline"]["state"])
        self.assertIn("Run again · CPU Floor Check", self.page())
        with patch.object(Path, "read_text", return_value="new source"):
            self.assertEqual("needs", self.store.model_status(1)["models"]["a"]["state"])

    def test_legacy_and_untrusted_versions_never_count_as_current(self):
        from core.chat.lab_store import SCHEMA
        db = self.store.db
        db.conn.execute(SCHEMA.split(",\n    version")[0] + ")")
        db.conn.execute("INSERT INTO lab_runs(id,user_id,recipe,state) VALUES ('old',1,'ask_cpu_floor','completed')")
        self.assertEqual("needs", self.store.model_status(1)["models"]["baseline"]["state"])
        run = self.store.request_run(1, "ask_cpu_floor")
        self.store.report(1, {"run": run, "state": "completed", "version": "/private",
                              "scorecard": {"baseline": {"first": .5}}})
        self.assertEqual("", self.store.recent(1)[0]["version"])
        self.assertEqual("6 need run", self.store.model_status(1)["summary"])

    def test_busy_gpu_stays_queued_and_retry_targets_failed_recipe(self):
        run = self.store.request_run(1, "calcium_p4_cuda")
        self.store.report(1, {"run": run, "state": "running", "note": "blocked"})
        self.assertEqual(run, self.store.directive(1)["start"]["run"])
        self.assertIn("3 need run · 3 queued", self.page())
        self.store.report(1, {"run": run, "state": "running", "stage": "SUPPORT epoch 2/5"})
        self.assertNotIn("verify GPU readiness", self.page())
        self.assertIn("SUPPORT epoch 2/5", self.page())
        self.store.report(1, {"run": run, "state": "failed", "note": "timeout"})
        html = self.page()
        self.assertIn("3 need run · 3 failed", html)
        self.assertIn("Stopped at its time limit.", html)
        self.assertIn("Run again · P4 Recording Bake-Off", html)
        self.assertNotIn("Run again · Synthetic", html)

    def test_request_rules(self):
        with self.assertRaises(Refused):
            self.store.request_run(1, "bash -c x")
        run = self.store.request_run(1, "ask_cpu_floor")
        with self.assertRaises(Refused):
            self.store.request_run(1, "ask_cpu_floor")
        self.assertEqual({"start": {"run": run, "recipe": "ask_cpu_floor"}}, self.store.directive(1))
        self.assertEqual({}, self.store.directive(2))

    def test_lifecycle_and_stop(self):
        run = self.store.request_run(1, "calcium_synthetic_cuda")
        self.assertFalse(self.store.report(2, {"run": run, "state": "running"}))
        self.assertTrue(self.store.report(1, {"run": run, "state": "running", "stage": "train", "progress": 40}))
        self.store.request_stop(1, run)
        self.assertEqual([run], self.store.directive(1)["stop"])
        self.assertTrue(self.store.report(1, {"run": run, "state": "stopped"}))
        self.assertEqual("stopped", self.store.recent(1)[0]["state"])
        self.assertFalse(self.store.report(1, {"run": run, "state": "completed", "scorecard": {"a": {"b": 1}}}))

    def test_queued_stop_is_immediate_and_stale_expires(self):
        run = self.store.request_run(1, "ask_cpu_floor")
        self.store.request_stop(1, run)
        self.assertEqual("stopped", self.store.recent(1)[0]["state"])
        self.store.request_run(1, "ask_cpu_floor")
        self.now += 7 * 3600
        self.assertEqual({}, self.store.directive(1))

    def test_scorecard_is_numeric_only(self):
        card = {"SUPPORT": {"mse": 0.5, "path": "C:/private/movie.npy", "psnr": float("nan"), "nested": {"x": 1}},
                "C:/secret": {"mse": 1}, "bad": "text"}
        self.assertEqual({"SUPPORT": {"mse": 0.5}}, clean_scorecard(card))
        run = self.store.request_run(1, "calcium_synthetic_cuda")
        self.store.report(1, {"run": run, "state": "running"})
        self.store.report(1, {"run": run, "state": "completed", "scorecard": card, "note": "see C:/private"})
        done = self.store.recent(1)[0]
        self.assertEqual({"SUPPORT": {"mse": 0.5}}, done["scorecard"])
        self.assertEqual("", done["note"])
        self.assertEqual(done["id"], self.store.latest_cards(1)["calcium"]["id"])


class Runner(unittest.TestCase):
    def test_epoch_reports_only_known_stage_and_numbers(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "log"
            path.write_text("private epoch 1/2 loss x\nConvAttn epoch 2/5 loss 0.01 private\n")
            runner = lab_runner.LabRunner()
            run = {"id": "r", "log": path, "stage": ""}
            runner._report_epoch(run)
            runner._report_epoch(run)
            self.assertEqual([{"run": "r", "state": "running", "stage": "ConvAttn epoch 2/5",
                               "progress": 68}], runner.take())

    def test_parse_table(self):
        text = "model      first      top3\nbaseline     0.500     0.900\nignored line\n"
        self.assertEqual({"baseline": {"first": 0.5, "top3": 0.9}}, lab_runner.parse_table(text))

    def test_gpu_admission(self):
        self.assertTrue(lab_runner.gpu_free({"vram": 24000, "apps": 0}))
        self.assertFalse(lab_runner.gpu_free({"vram": 24000, "apps": 1}))
        self.assertFalse(lab_runner.gpu_free({"vram": 1000, "apps": 0}))
        self.assertFalse(lab_runner.gpu_free({}))

    def test_gpu_recipe_blocked_when_busy_then_runs_and_reports_card(self):
        busy = {"vram": 24000, "apps": 2}
        runner = lab_runner.LabRunner(probe=lambda: busy, python=os.sys.executable, p4_movie="")
        runner.step({"start": {"run": "r1", "recipe": "ask_gpu_bakeoff"}})
        self.assertIsNone(runner.run)
        self.assertEqual("clients", runner.take()[0]["note"])

    def test_gpu_wait_events_only_send_known_codes(self):
        cases = [({"vram": 20479, "apps": 0}, "memory"), ({}, "blocked"),
                 ({"reason": "1234 private/app.exe"}, "blocked"), ({"reason": ["clients"]}, "blocked"),
                 ({"reason": "clients", "temp_c": 83}, "hot")]
        for code in ("memory", "hot", "clients", "activity", "reserved", "sampling", "blocked"):
            cases.append(({"reason": code}, code))
        for sample, expected in cases:
            with self.subTest(sample=sample):
                runner = lab_runner.LabRunner(probe=lambda: dict(sample, pid=1234, path="private/app.exe"))
                runner.step({"start": {"run": "r1", "recipe": "ask_gpu_bakeoff"}})
                self.assertEqual([{"run": "r1", "state": "running", "note": expected}], runner.take())

    def test_missing_local_movie_fails_without_running(self):
        runner = lab_runner.LabRunner(probe=lambda: {"vram": 24000, "apps": 0}, p4_movie="")
        runner.step({"start": {"run": "r1", "recipe": "calcium_p4_cuda"}})
        self.assertIsNone(runner.run)
        self.assertEqual("missing", runner.take()[0]["note"])

    def test_unknown_recipe_never_starts(self):
        started = []
        runner = lab_runner.LabRunner(popen=lambda *a, **k: started.append(a))
        runner.step({"start": {"run": "r1", "recipe": "evil"}})
        self.assertEqual([], started)

    def test_stop_kills_and_reports(self):
        killed = []

        class Proc:
            pid = 1
            def poll(self): return None
            def communicate(self): return ("", "")
            def kill(self): killed.append(1)

        runner = lab_runner.LabRunner(probe=lambda: {}, popen=lambda *a, **k: Proc())
        runner.step({"start": {"run": "r1", "recipe": "ask_cpu_floor"}})
        self.assertEqual("running", runner.take()[0]["state"])
        orig = lab_runner.kill_tree
        lab_runner.kill_tree = lambda proc: killed.append("tree")
        try:
            runner.step({"stop": ["r1"]})
        finally:
            lab_runner.kill_tree = orig
        self.assertEqual(["tree"], killed)
        self.assertEqual("stopped", runner.take()[0]["state"])
        self.assertIsNone(runner.run)

    def test_real_cpu_run_reports_numeric_card(self):
        # A harmless stand-in for the bake-off: prints the table the real one prints.
        script = "print('model first top3'); print('baseline 0.5 0.9')"
        runner = lab_runner.LabRunner(python=os.sys.executable)
        import subprocess
        real = subprocess.Popen
        runner.popen = lambda argv, **kw: real([os.sys.executable, "-c", script], **{k: v for k, v in kw.items()})
        runner.step({"start": {"run": "r1", "recipe": "ask_cpu_floor"}})
        runner.run["proc"].wait()
        runner.step({})
        events = runner.take()
        self.assertEqual("completed", events[-1]["state"])
        self.assertEqual(lab_recipes.recipe_version("ask_cpu_floor"), events[-1]["version"])
        self.assertEqual({"baseline": {"first": 0.5, "top3": 0.9}}, events[-1]["scorecard"])


if __name__ == "__main__":
    unittest.main()


class Exchange(unittest.TestCase):
    def test_only_paired_bertha_gets_directive_and_events_apply(self):
        from core.chat import routes
        db = FakeDb()
        old = (routes._setup["db"], routes._ask_companion_lanes)
        routes._setup["db"] = db
        routes._ask_companion_lanes = lambda lane, owner: "device-1" if owner == 1 else None
        try:
            run = routes.lab_store().request_run(1, "ask_cpu_floor")
            other = {"user_id": 1, "worker_id": "device-2"}
            self.assertEqual({}, routes._lab_exchange(other, {}))
            bertha = {"user_id": 1, "worker_id": "device-1"}
            self.assertEqual(run, routes._lab_exchange(bertha, {})["lab"]["start"]["run"])
            routes._lab_exchange(bertha, {"lab": [{"run": run, "state": "running", "progress": 5}]})
            self.assertEqual("running", routes.lab_store().recent(1)[0]["state"])
            self.assertEqual({}, routes._lab_exchange({"user_id": 2, "worker_id": "device-1"}, {}))
        finally:
            routes._setup["db"], routes._ask_companion_lanes = old
            routes._lab.clear()
