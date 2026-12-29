"""Studio #421: Deeter Lab allowlist, run store, check-in piggyback and Bertha's runner."""

import json
import os
import sqlite3
import tempfile
import unittest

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
        self.assertEqual("blocked", runner.take()[0]["note"])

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
