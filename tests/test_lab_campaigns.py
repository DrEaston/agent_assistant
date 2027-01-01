"""Studio #428. No local model, GPU, credential or recording required."""
import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from apps.issues import connector, routes as studio
from core.chat import lab_recipes, routes
from core.chat.lab_scoring import champion, clean_scorecard
from core.chat.lab_store import LabStore, Refused, SCHEMA
from core.connector.tools import ToolError
from scripts import lab_runner
from tests.test_lab import FakeDb

KIWI = "kiwi_autonomous_ladder"
CALCIUM = "calcium_autonomous_ladder"
FREE = {"vram": 20480, "apps": 0, "graphics": 10, "engines": 5, "temp_c": 82}
DEV = dict(args=.8, unwanted_write_rate=0, unwanted_read_rate=.1, invalid=.01)
P4 = dict(dff_snr_gain=2, spike_correlation=.6, abs_peak_shift=1, false_activity_rate=.1)


class CampaignTests(unittest.TestCase):
    def test_semantic_router_recipe_and_export(self):
        rid = "ask_semantic_router"
        spec = lab_recipes.recipe(rid)
        self.assertEqual((spec["family"], spec["gpu"], spec["timeout"]), ("ask", True, 1800))
        self.assertTrue(lab_recipes.recipe_version(rid))
        self.assertEqual(lab_recipes.build_argv(rid, python="python", out="out"),
                         ["python", "-m", "scripts.ask_deeter_bakeoff.semantic_router", "--out", "out"])
        rows = {name: dict(DEV) for name in spec["models"]}
        self.assertEqual(clean_scorecard(rows), rows)
        self.assertEqual(clean_scorecard({**rows, "baseline": DEV}, rid), rows)
        self.assertEqual(clean_scorecard(rows, "ask_architecture_ablation"), {})

    def test_calcium_v2_recipe_and_quiet_gain(self):
        rid = "calcium_v2_bakeoff"
        spec = lab_recipes.recipe(rid)
        self.assertTrue(spec["gpu"])
        self.assertEqual(spec["family"], "calcium")
        argv = lab_recipes.build_argv(rid, python="python", out="out", p4_movie="movie.npy")
        for flag, value in [("--preset", "v2_bakeoff"), ("--device", "cuda"),
                            ("--max-vram-gb", "20"), ("--movie", "movie.npy")]:
            self.assertEqual(argv[argv.index(flag) + 1], value)
        rows = {name: dict(P4, quiet_snr_gain=1.25)
                for name in ("SUPPORT", "ConvAttn", "DenoiseUNet", "Mean4", "Median4")}
        self.assertEqual(clean_scorecard({**rows, "unknown": P4}, rid), rows)
        self.assertEqual(clean_scorecard(rows), rows)

    def test_support_deep_sweep_recipe_and_scores(self):
        rid = "calcium_support_deep_sweep"
        spec = lab_recipes.recipe(rid)
        self.assertTrue(spec["gpu"])
        self.assertEqual(spec["family"], "calcium")
        argv = lab_recipes.build_argv(rid, python="python", out="out", p4_movie="movie.npy")
        for flag, value in [("--preset", "support_deep_sweep"), ("--device", "cuda"),
                            ("--max-vram-gb", "20"), ("--movie", "movie.npy")]:
            self.assertEqual(argv[argv.index(flag) + 1], value)
        rows = {f"k{k}-{loss}-SUPPORT": P4 for k in (2, 3)
                for loss in ("anscombe_l1", "mse", "anscombe_mse")}
        card = {**rows, "k3-mse-ConvAttn": P4, "k2-l1-SUPPORT": P4, "k4-mse-SUPPORT": P4}
        self.assertEqual(clean_scorecard(card, rid), rows)
        self.assertEqual(clean_scorecard(rows), rows)
        self.assertEqual(len(clean_scorecard(rows, "calcium_loss_sweep")), 2)

    def setUp(self):
        self.db = FakeDb()
        self.now = 1000
        self.notes = Mock()
        self.store = LabStore(self.db, lambda: self.now, self.notes)

    def test_migration_and_racing_starts_and_dispatch(self):
        self.db.conn.execute(SCHEMA)
        self.db.conn.execute("INSERT INTO lab_runs(id,user_id,recipe,state) VALUES ('old',1,'ask_cpu_floor','completed')")
        def start(_):
            try:
                return self.store.start_campaign(1, KIWI)
            except Refused:
                return None

        with ThreadPoolExecutor(3) as pool:
            starts = list(pool.map(start, range(5)))
            self.assertEqual(1, len({r["campaign_id"] for r in starts}))
            self.assertEqual(4, sum(bool(r.get("already_covered")) for r in starts))
            jobs = list(pool.map(self.store.directive, [1] * 5))
        self.assertEqual([jobs[0]] * 5, jobs)
        self.assertIsNone(self.store.recent(1)[-1]["campaign_id"])
        self.assertEqual(2, len(self.store.recent(1)))
        self.assertEqual({}, self.store.directive(2))

    def test_pause_before_and_during_run_duplicate_timeout_then_stop_in_cooldown(self):
        cid = self.store.start_campaign(1, KIWI)["campaign_id"]
        first = self.store.directive(1)["start"]
        self.store.pause_campaign(1, cid)
        self.now += 29000
        self.assertEqual({}, self.store.directive(1))
        with self.assertRaises(Refused):
            self.store.request_run(1, "ask_cpu_floor")
        self.store.resume_campaign(1, cid)
        self.assertEqual(first, self.store.directive(1)["start"])
        self.store.report(1, dict(first, state="running"))
        self.store.pause_campaign(1, cid)
        self.assertEqual(first, self.store.directive(1)["recover"])
        event = dict(first, state="timeout")
        self.assertFalse(self.store.report(2, event))
        self.assertTrue(self.store.report(1, event))
        self.assertFalse(self.store.report(1, event))
        self.assertEqual([1], self.store.active_campaigns(1)[0]["failed"])
        self.store.resume_campaign(1, cid)
        self.now += 44
        self.assertEqual({}, self.store.directive(1))
        self.now += 1
        second = self.store.directive(1)["start"]
        self.assertEqual("ask_gpu_bakeoff", second["recipe"])
        self.assertFalse(self.store.report(1, dict(first, state="completed")))
        self.store.report(1, dict(second, state="failed"))
        self.store.stop_campaign(1, cid)
        self.now += 100
        self.assertEqual({}, self.store.directive(1))

    def test_stop_running_cannot_be_revived(self):
        cid = self.store.start_campaign(1, KIWI)["campaign_id"]
        job = self.store.directive(1)["start"]
        self.store.report(1, dict(job, state="running"))
        self.store.stop_campaign(1, cid)
        self.assertEqual([job["run"]], self.store.directive(1)["stop"])
        self.store.report(1, dict(job, state="completed"))
        self.assertEqual("stopped", self.store.recent(1)[0]["state"])
        self.assertEqual([], self.store.active_campaigns(1))
        self.assertEqual({}, self.store.directive(1))

    def test_fifo_completion_and_stop_at_equal_timestamps(self):
        first = self.store.start_campaign(1, KIWI, cooldown_seconds=0)["campaign_id"]
        self.store.pause_campaign(1, first)
        second = self.store.start_campaign(1, CALCIUM, cooldown_seconds=10)
        third = self.store.start_campaign(1, "full_dual_track", cooldown_seconds=0)
        self.assertEqual(["queued", "queued"], [second["state"], third["state"]])
        with self.assertRaises(Refused):
            self.store.resume_campaign(1, second["campaign_id"])
        self.store.resume_campaign(1, first)
        for _ in lab_recipes.KIWI:
            self.store.report(1, dict(self.store.directive(1)["start"], state="completed"))
        self.assertEqual(second["campaign_id"], self.store.active_campaigns(1)[0]["id"])
        self.assertEqual({}, self.store.directive(1))
        self.now += 10
        job = self.store.directive(1)["start"]
        self.store.report(1, dict(job, state="running"))
        self.store.stop_campaign(1, second["campaign_id"])
        self.assertEqual({"stop": [job["run"]]}, self.store.directive(1))
        self.assertEqual(5, len(self.store.recent(1)))
        self.store.report(1, dict(job, state="stopped"))
        self.assertEqual(third["campaign_id"], self.store.directive(1)["start"]["campaign"])

    def test_capacity_after_dedup_and_repeated_steps(self):
        self.store.start_campaign(1, KIWI)
        presets = {str(n): dict(lab_recipes.CAMPAIGNS[KIWI], steps=(lab_recipes.KIWI[0],) * n)
                   for n in range(2, 9)}
        with patch.dict(lab_recipes.CAMPAIGNS, presets):
            for n in range(2, 8):
                self.assertEqual("queued", self.store.start_campaign(1, str(n))["state"])
            self.assertTrue(self.store.start_campaign(1, "7")["already_covered"])
            with self.assertRaises(Refused):
                self.store.start_campaign(1, "8")
            self.assertEqual("running", self.store.start_campaign(2, "8")["state"])

    def test_remaining_coverage_and_cancel(self):
        full = self.store.start_campaign(1, "full_dual_track")
        self.assertEqual(full["campaign_id"], self.store.start_campaign(1, KIWI)["already_covered_by"])
        self.store.report(1, dict(self.store.directive(1)["start"], state="completed"))
        queued = self.store.start_campaign(1, KIWI)
        self.assertEqual("queued", queued["state"])
        self.assertEqual(full["campaign_id"], self.store.start_campaign(1, CALCIUM)["already_covered_by"])
        self.store.stop_campaign(1, queued["campaign_id"])
        self.assertEqual(full["campaign_id"], self.store.active_campaigns(1)[0]["id"])
        with self.assertRaises(Refused):
            self.store.cancel_queued(1, full["campaign_id"])

    def test_gpu_wait_reasons_keep_same_step_queued_until_running(self):
        self.store.start_campaign(1, KIWI, cooldown_seconds=10)
        job = self.store.directive(1)["start"]
        for reason, text in {
            "clients": "Lab found a possible competing GPU workload.",
            "memory": "under 20 GiB VRAM free.",
            "activity": "GPU or memory load was high in the last Lab sample.",
            "reserved": "Bertha's GPU is reserved.",
            "sampling": "confirming the GPU is quiet.",
            "blocked": "Lab couldn't verify GPU readiness.",
            "1234 private/app.exe": "Lab couldn't verify GPU readiness.",
        }.items():
            with self.subTest(reason=reason):
                self.store.report(1, dict(job, state="running", note=reason))
                self.assertEqual("Waiting: " + text, self.store.active_campaigns(1)[0]["blocker"])
                self.assertEqual(job, self.store.directive(1)["start"])
        self.store.report(1, dict(job, state="running", stage="train"))
        self.assertFalse(self.store.active_campaigns(1)[0]["blocker"])

    def test_hot_queued_retry(self):
        self.store.start_campaign(1, KIWI, cooldown_seconds=10)
        job = self.store.directive(1)["start"]
        self.store.report(1, dict(job, state="running", note="hot"))
        self.assertEqual("Cooling down: GPU above 82 C", self.store.active_campaigns(1)[0]["blocker"])
        self.assertEqual({}, self.store.directive(1))
        self.now += 10
        self.assertEqual(job, self.store.directive(1)["start"])

    def test_dual_track_finite_guarded_and_numeric(self):
        self.store.start_campaign(1, "full_dual_track", cooldown_seconds=0)
        for rid in lab_recipes.KIWI + lab_recipes.CALCIUM:
            job = self.store.directive(1)["start"]
            self.assertEqual(rid, job["recipe"])
            card = {"private/path": {"mse": 1}, "dev": {**DEV, "private": 2}, "blind": {"args": .99},
                    "SUPPORT": P4, "ConvAttn": dict(P4, dff_snr_gain=4, spike_correlation=.1)}
            self.store.report(1, dict(job, state="completed", scorecard=card, stage="private"))
        self.assertEqual({}, self.store.directive(1))
        result = self.store.campaigns(1)[0]
        self.assertEqual("completed", result["state"])
        self.assertEqual("ask_hybrid_sweep", result["champions"]["ask"]["recipe"])
        self.assertEqual("SUPPORT", result["champions"]["calcium"]["row"])
        self.assertEqual([29] * 4 + [18] * 4, [call.args[1] for call in self.notes.call_args_list])
        self.assertNotIn("private", str(self.notes.call_args_list) + str(self.store.recent(1)))

    def test_note_outbox_retries_and_owner_checked_insert_deduplicates(self):
        self.db.conn.executescript("CREATE TABLE projects(id,user_id); INSERT INTO projects VALUES(29,1);"
                                   "CREATE TABLE notes(project_id,content)")
        self.store.start_campaign(1, KIWI, cooldown_seconds=0)
        job = self.store.directive(1)["start"]
        self.store.report(1, dict(job, state="failed"))
        self.notes.side_effect = OSError()
        self.assertIn("start", self.store.directive(1))
        self.notes.side_effect = None
        self.store.directive(1)
        self.store.directive(1)
        self.assertEqual(2, self.notes.call_count)
        _, project, run, note = self.notes.call_args.args
        for owner in (2, 1, 1):
            routes._lab_note(self.db, owner, project, run, note)
        self.assertEqual(1, self.db.conn.execute("SELECT count(*) FROM notes").fetchone()[0])

    def test_guardrails_and_window(self):
        current = champion("ask_hybrid_sweep", "1", {"dev": DEV}, None)
        for metrics in ({"args": 1}, dict(DEV, args=.9, unwanted_write_rate=.01),
                        dict(DEV, args=.9, invalid=.02), dict(DEV, args=.9, unwanted_read_rate=.2)):
            self.assertEqual(current, champion("ask_qlora_sweep", "2", {"dev": metrics}, current))
        self.assertEqual("2", champion("ask_qlora_sweep", "2", {"dev": dict(DEV, args=.9)}, current)["run"])
        current = champion("calcium_p4_cuda", "1", {"SUPPORT": P4}, None)
        other = {"k2-default-SUPPORT": dict(P4, dff_snr_gain=9)}
        self.assertEqual(current, champion("calcium_context_sweep", "2", other, current))
        self.assertEqual({}, clean_scorecard({"secret": {"first": 1}, "dev": {"args": float("inf"), "a/b": 9}}))


class RunnerTests(unittest.TestCase):
    def test_temperature_compute_vram_and_probe(self):
        self.assertTrue(lab_runner.gpu_free(FREE))
        for change in (dict(temp_c=83), dict(vram=20479), dict(apps=1)):
            self.assertFalse(lab_runner.gpu_free({**FREE, **change}))
        with patch.object(lab_runner.shutil, "which", return_value="nvidia-smi"), patch.object(
                lab_runner.subprocess, "check_output", side_effect=["20480", "", "82", OSError()]) as probe:
            self.assertTrue(lab_runner.gpu_free(lab_runner.local_gpu_sample()))
            self.assertIn("--query-gpu=temperature.gpu", probe.call_args.args[0])
            self.assertEqual({}, lab_runner.local_gpu_sample())
        runner = lab_runner.LabRunner(probe=lambda: dict(FREE, temp_c=83))
        runner.step({"start": {"run": "r", "recipe": "ask_gpu_bakeoff"}})
        self.assertEqual("hot", runner.take()[0]["note"])

    def test_journal_reboot_survivor_resume_and_lost_ack(self):
        with tempfile.TemporaryDirectory() as root:
            popen = Mock()
            popen.return_value.poll.return_value = None
            job = {"run": "r", "recipe": "calcium_synthetic_cuda"}
            def boot():
                return lab_runner.LabRunner(state_dir=root, clock=lambda: 10, popen=popen, probe=lambda: FREE)
            runner = boot()
            runner.step({"start": job})
            saved = runner.saved
            runner = boot()
            with patch.object(lab_runner, "_alive", return_value=True):
                runner.step({"recover": job})
            self.assertEqual(1, popen.call_count)
            runner = boot()
            runner.step({"recover": job})
            self.assertIn("--resume", popen.call_args.args[0])
            self.assertEqual(saved, runner.saved)
            folder = Path(root) / saved["checkpoint"]
            (folder / "out").mkdir()
            (folder / "out" / "scorecard.json").write_text(json.dumps({"SUPPORT": P4}))
            (folder / "exit.json").write_text("0")
            runner = boot()
            runner.step({"recover": job})
            event = runner.take()
            self.assertEqual("completed", event[0]["state"])
            self.assertEqual(event, boot().take())
            self.assertNotIn(root, str(event))
            runner.step({"ack": "r"})
            self.assertEqual([], boot().take())

    def test_supervisor_with_stand_in_process(self):
        # Exercise real Windows file locking and numeric export, without a model.
        with tempfile.TemporaryDirectory() as root:
            job = {"run": "r", "recipe": "ask_cpu_floor"}
            runner = lab_runner.LabRunner(state_dir=root)
            argv = [sys.executable, "-c", "print('model first'); print('baseline 0.7')"]
            with patch.object(lab_runner, "build_argv", return_value=argv):
                runner.step({"start": job})
            runner.run["proc"].wait(timeout=15)
            runner.step({"recover": job})
            self.assertEqual({"baseline": {"first": .7}}, runner.take()[0]["scorecard"])

    def test_restart_without_authority_or_after_deadline_never_launches(self):
        for response in ({"stop": ["r"]}, {}, {"recover": {"run": "r", "recipe": "ask_cpu_floor"}}):
            with tempfile.TemporaryDirectory() as root:
                start = Mock()
                first = lab_runner.LabRunner(state_dir=root, popen=start, clock=lambda: 1)
                first.step({"start": {"run": "r", "recipe": "ask_cpu_floor"}})
                after = lab_runner.LabRunner(state_dir=root, popen=start, clock=lambda: 700)
                after.step(response)
                self.assertEqual(1, start.call_count)
                self.assertIn(after.take()[0]["state"], ("failed", "stopped"))


class ControlTests(unittest.TestCase):
    def setUp(self):
        db = FakeDb()
        self.admin = True
        db.get_user_by_id = lambda uid: {"role": "admin" if self.admin else "user"}
        self.owner = 1
        self.paired = True
        for context in (patch.dict(routes._setup, db=db), patch.dict(routes._lab, clear=True),
                        patch.dict(routes._lab_versions, clear=True), patch.dict(studio._state, db=db),
                        patch.object(routes, "_ask_companion_lanes", lambda *a: "device" if self.paired else None),
                        patch.object(connector, "get_current_user_id", lambda: self.owner),
                        patch.object(studio, "_user_id", lambda: self.owner),
                        patch.object(routes, "research_view", return_value={})):
            context.start()
            self.addCleanup(context.stop)
        self.tools = connector.lab_tools()

    def test_calibration_reaches_status_and_project_for_single_run_and_campaign(self):
        rid = "calcium_eval_calibrate"
        store = routes.lab_store()
        store.note_callback = notes = Mock()
        self.tools.call("lab_start_run", {"recipe_id": rid})
        runner = lab_runner.LabRunner(popen=Mock(), python=sys.executable, p4_movie=__file__)
        runner.step(store.directive(1))
        runner.run["proc"].poll.return_value = 0
        for radius in range(2, 7):
            folder = runner.run["out"] / f"radius-{radius}"
            folder.mkdir(parents=True)
            rows = {method: dict(radius=radius, active_cells=radius + i, cells=50,
                                 silent_regions=30, false_activity_rate=i / 30,
                                 threshold=4.5, shifted_rate=.005, private=123, trace=[1, 2])
                    for i, method in enumerate(("Raw", "Mean4", "Median4", "Truth"))}
            (folder / "scorecard.json").write_text(json.dumps(rows))
        runner.step({})
        event = runner.take()[0]
        self.assertEqual("completed", event["state"])
        card = event["scorecard"]
        self.assertEqual(15, len(card))
        self.assertNotIn("private", str(card))
        self.assertNotIn("trace", str(card))
        self.assertNotIn("flagged_silent", str(card))
        self.assertEqual({}, clean_scorecard(card, "calcium_p4_cuda"))
        self.assertEqual({"Raw": {"radius": 3}}, clean_scorecard({"Raw": {"radius": 3}}, rid))
        card["r3-Raw"]["flagged_silent"] = 42
        card["r7-Raw"] = card["r3-Raw"]
        self.assertTrue(store.report(1, event))
        public = self.tools.call("lab_status", {})["runs"][0]["scorecard"]
        self.assertEqual(15, len(public))
        self.assertEqual(0, public["r3-Raw"]["flagged_silent"])
        self.assertEqual(2, public["r6-Median4"]["flagged_silent"])
        store.start_campaign(1, CALCIUM)
        job = store.directive(1)["start"]
        self.assertTrue(store.report(1, dict(job, state="completed", scorecard=card)))
        store.directive(1)
        self.assertFalse(store.active_campaigns(1)[0]["champions"])
        self.assertEqual(2, notes.call_count)
        for call in notes.call_args_list:
            owner, project, _, note = call.args
            self.assertEqual((1, 18), (owner, project))
            self.assertEqual(15, note.count("silent flagged"))
            self.assertIn("r3-Raw active 3/50, silent flagged 0/30, threshold 4.5, shifted rate 0.005", note)
            self.assertIn("r6-Median4 active 8/50, silent flagged 2/30", note)

    def test_mcp_admin_owner_pair_and_allowlist(self):
        call = self.tools.call
        self.assertTrue(self.tools.tools["lab_status"].read_only)
        self.admin = False
        for name in self.tools.tools:
            with self.assertRaises(ToolError):
                call(name, {})
        self.admin = True
        self.paired = False
        with self.assertRaises(ToolError):
            call("lab_start_run", {"recipe_id": "ask_cpu_floor"})
        self.paired = True
        for args in ({"campaign_key": KIWI, "user_id": 2}, {"campaign_key": "bad"}):
            with self.assertRaises(ToolError):
                call("lab_start_campaign", args)
        result = call("lab_start_campaign", {"campaign_key": KIWI})
        self.assertEqual("running", result["state"])
        cid = {"campaign_id": result["campaign_id"]}
        self.assertEqual([], call("lab_status", {})["runs"])
        self.owner = 2
        with self.assertRaises(ToolError):
            call("lab_stop_campaign", cid)
        self.owner = 1
        call("lab_stop_campaign", cid)
        self.assertIn("run_id", call("lab_start_run", {"recipe_id": "ask_cpu_floor"}))

    def test_campaign_button_uses_latest_state_unless_another_campaign_is_active(self):
        app = FastAPI()
        app.include_router(studio.router)
        client = TestClient(app)
        kiwi = dict(id="first", campaign_key=KIWI, champions={})
        campaigns = [kiwi]

        def start_form(page, key):
            return page.split(f'name="campaign" value="{key}"', 1)[1].split("</form>", 1)[0]

        with patch.object(studio, "admin"), patch.object(routes.lab_store(), "campaigns", return_value=campaigns):
            for state in ("completed", "stopped", "failed"):
                with self.subTest(state=state):
                    kiwi["state"] = state
                    page = client.get("/lab").text
                    self.assertIn(">Run again</button>", start_form(page, KIWI))
                    self.assertIn(">Start campaign</button>", start_form(page, CALCIUM))

            campaigns.append(dict(id="second", campaign_key=CALCIUM, state="running", champions={}))
            self.assertIn(">Queue next &middot; Kiwi</button>", start_form(client.get("/lab").text, KIWI))

    def test_web_and_connector_share_queue(self):
        app = FastAPI()
        app.include_router(studio.router)
        client = TestClient(app)
        call = self.tools.call
        with patch.object(studio, "admin"):
            page = client.post("/lab/campaign/start", data={"campaign": KIWI}).text
            self.assertIn("Queue next", page)
            self.assertIn("Running now", page)
            result = call("lab_start_campaign", {"campaign_key": "full_dual_track",
                                                 "requested_by": "Tester", "reason": "Compare scores"})
            self.assertEqual("queued", result["state"])
            status = call("lab_status", {})
            self.assertEqual("web", next(c for c in status["campaigns"] if c["state"] == "running")["requested_by"])
            self.assertEqual("Compare scores", status["queue"][0]["reason"])
            self.assertNotIn("user_id", status["queue"][0])
            page = client.post("/lab/campaign/start", data={"campaign": CALCIUM}).text
            for label in ("Already covered", "Up next", "Tester", "Compare scores", "Remove"):
                self.assertIn(label, page)
            client.post("/lab/campaign/cancel", data={"campaign": result["campaign_id"]})
            self.assertEqual([], call("lab_status", {})["queue"])

    def test_forms_paired_version_and_ack(self):
        app = FastAPI()
        app.include_router(studio.router)
        client = TestClient(app, follow_redirects=False)
        with patch.object(studio, "admin", side_effect=HTTPException(403)):
            self.assertEqual(403, client.post("/lab/campaign/start", data={"campaign": KIWI}).status_code)
        with patch.object(studio, "admin"):
            self.assertIn("Start campaign", client.get("/lab").text)
            self.assertEqual(303, client.post("/lab/campaign/start", data={"campaign": KIWI}).status_code)
            cid = routes.lab_store().active_campaigns(1)[0]["id"]
            self.assertIn("Step 1/4", client.get("/lab").text)
            who = {"user_id": 1, "worker_id": "device"}
            self.assertEqual({}, routes._lab_exchange(who, {}))
            job = routes._lab_exchange(who, {"lab_version": 2})["lab"]["start"]
            event = dict(job, state="failed")
            for _ in range(2):
                reply = routes._lab_exchange(who, {"lab_version": 2, "lab": [event]})
                self.assertEqual(job["run"], reply["lab"]["ack"])
            self.assertIn("Step 2/4", client.get("/lab").text)
            for action in ("pause", "resume", "stop"):
                url = "/lab/campaign/" + action
                self.assertIn(url, client.get("/lab").text)
                self.assertEqual(303, client.post(url, data={"campaign": cid}).status_code)
            self.assertFalse(routes.lab_store().active_campaigns(1))
