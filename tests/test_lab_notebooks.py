"""Tests for the Deeter Lab -> Research Notebooks bridge."""
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.assistant import routes as assistant_routes
from apps.issues import connector as studio_connector
from apps.issues import routes as studio_routes
from core.chat import lab_recipes, routes as chat_routes
from core.chat.lab_notebooks import LabNotebookStore, notebook_slug
from core.chat.lab_store import LabStore
from tests.test_lab import FakeDb

CALCIUM_CARDS = {
    "calcium_eval_calibrate": {
        "Raw": {"radius": 3.0, "threshold": 7.2, "active_cells": 39.0, "cells": 150.0,
                "silent_regions": 30.0, "false_activity_rate": 0.0},
        "Mean4": {"mse": 1579.2, "psnr": 48.77, "dff_snr_gain": 0.759, "abs_peak_shift": 12.6,
                  "amplitude_ratio": 0.737, "spike_correlation": 0.005, "false_activity_rate": 0.067},
        "Median4": {"mse": 1627.3, "psnr": 48.64, "dff_snr_gain": 0.780, "abs_peak_shift": 9.83,
                    "amplitude_ratio": 0.755, "spike_correlation": 0.028, "false_activity_rate": 0.067},
    },
    "calcium_synthetic_cuda": {
        "Median4": {"mse": 33.46, "psnr": 21.92, "dff_snr_gain": 0.816, "abs_peak_shift": 10.0,
                    "amplitude_ratio": 0.774, "spike_correlation": 0.023, "false_activity_rate": 0.0},
        "SUPPORT": {"mse": 34.21, "psnr": 21.82, "dff_snr_gain": 1.610, "abs_peak_shift": 6.88,
                    "amplitude_ratio": 0.394, "spike_correlation": 0.015, "false_activity_rate": 0.0},
        "ConvAttn": {"mse": 28.99, "psnr": 22.54, "dff_snr_gain": 1.198, "abs_peak_shift": 10.25,
                     "amplitude_ratio": 0.895, "spike_correlation": 0.043, "false_activity_rate": 0.0},
    },
    "calcium_p4_cuda": {
        "Median4": {"mse": 1627.3, "psnr": 48.64, "dff_snr_gain": 0.780, "abs_peak_shift": 9.83,
                    "amplitude_ratio": 0.755, "spike_correlation": 0.028, "false_activity_rate": 0.067},
        "SUPPORT": {"mse": 3939.5, "psnr": 44.80, "dff_snr_gain": 0.802, "abs_peak_shift": 11.17,
                    "amplitude_ratio": 0.753, "spike_correlation": 0.048, "false_activity_rate": 0.067},
        "ConvAttn": {"mse": 3660.0, "psnr": 45.12, "dff_snr_gain": 0.750, "abs_peak_shift": 13.05,
                     "amplitude_ratio": 0.724, "spike_correlation": 0.030, "false_activity_rate": 0.067},
    },
    "calcium_context_sweep": {
        "k2-default-SUPPORT": {"mse": 6790.2, "psnr": 42.44, "dff_snr_gain": 0.911, "abs_peak_shift": 11.14,
                               "amplitude_ratio": 0.772, "spike_correlation": 0.057, "false_activity_rate": 0.10},
        "k2-default-ConvAttn": {"mse": 1633.7, "psnr": 48.62, "dff_snr_gain": 0.751, "abs_peak_shift": 11.93,
                                "amplitude_ratio": 0.719, "spike_correlation": 0.041, "false_activity_rate": 0.067},
        "k8-default-SUPPORT": {"mse": 2366.0, "psnr": 47.01, "dff_snr_gain": 0.793, "abs_peak_shift": 12.49,
                               "amplitude_ratio": 0.786, "spike_correlation": 0.073, "false_activity_rate": 0.067},
    },
}

KIWI_FLOOR = {
    "baseline": {"first": 0.812, "top3": 0.812, "args": 0.750, "ask-P": 0.667, "ask-R": 1.0, "p50-ms": 0.017},
}


class ProjectFakeDb(FakeDb):
    """In-memory SQLite DB with projects and project_artifacts tables for end-to-end tests."""
    def __init__(self):
        super().__init__()
        self.conn.executescript("""
            CREATE TABLE projects (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL,
                description TEXT DEFAULT '', category TEXT DEFAULT 'work', priority_score INTEGER DEFAULT 3
            );
            CREATE TABLE project_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL, action_id INTEGER,
                title TEXT NOT NULL, slug TEXT NOT NULL, public_slug TEXT DEFAULT '',
                artifact_type TEXT DEFAULT 'report', content_markdown TEXT DEFAULT '',
                status TEXT DEFAULT 'draft', is_public INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(project_id, slug)
            );
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL, content TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO projects(id, user_id, name, description) VALUES
                (18, 1, 'Calcium Denoising', 'Calcium imaging model comparisons'),
                (29, 1, 'Kiwi Tool Router', 'Local model tool-choice preparation');
        """)
        self.conn.commit()

    def get_project_by_id(self, project_id):
        return self.conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()

    def get_project_artifacts(self, project_id):
        return self.conn.execute(
            "SELECT * FROM project_artifacts WHERE project_id=? ORDER BY updated_at DESC, id DESC", (project_id,)
        ).fetchall()


class LabNotebookTests(unittest.TestCase):
    def setUp(self):
        self.db = ProjectFakeDb()
        self.now = 1798590000.0
        self.notebooks = LabNotebookStore(self.db, clock=lambda: self.now)
        self.store = LabStore(
            self.db,
            clock=lambda: self.now,
            cooldown_seconds=0,
            notebook_callback=self.notebooks.sync_campaign,
        )

    def _run_calcium_campaign(self):
        cid = self.store.start_campaign(1, "calcium_autonomous_ladder", cooldown_seconds=0)["campaign_id"]
        run_ids = []
        for step in lab_recipes.CALCIUM:
            self.now += 10
            job = self.store.directive(1)["start"]
            self.assertEqual(job["recipe"], step)
            run_ids.append(job["run"])
            self.store.report(1, {"run": job["run"], "state": "running", "progress": 50})
            self.now += 20
            self.store.report(1, {
                "run": job["run"],
                "state": "completed",
                "scorecard": {**CALCIUM_CARDS[step], "private_path": "C:/secret/movie.tif"},
                "version": "a" * 64,
            })
        return cid, run_ids

    def _run_kiwi_with_three_failures(self):
        cid = self.store.start_campaign(1, "kiwi_autonomous_ladder", cooldown_seconds=0)["campaign_id"]
        run_ids = []
        # Step 1 succeeds (CPU floor); steps 2, 3, 4 fail.
        outcomes = [
            ("ask_cpu_floor", "completed", {"scorecard": KIWI_FLOOR, "version": "b" * 64}),
            ("ask_gpu_bakeoff", "failed", {"note": "crashed"}),
            ("ask_hybrid_sweep", "failed", {"note": "missing"}),
            ("ask_qlora_sweep", "failed", {"note": "missing"}),
        ]
        for expected_recipe, state, extra in outcomes:
            self.now += 10
            job = self.store.directive(1)["start"]
            self.assertEqual(job["recipe"], expected_recipe)
            run_ids.append(job["run"])
            self.store.report(1, {"run": job["run"], "state": state, **extra})
        return cid, run_ids

    def test_heldout_recordings_compare_only_matched_controls(self):
        from pathlib import Path
        from core import ui
        from core.chat.lab_scoring import HELDOUT_ROWS
        from apps.issues.lab_summary import summarize

        run = self.store.request_run(1, lab_recipes.HELDOUT)
        control = dict(dff_snr_gain=.7, abs_peak_shift=1, spike_correlation=.6, false_activity_rate=.05)
        card = {name: dict(control) for name in HELDOUT_ROWS}
        card["R1-SUPPORT"]["dff_snr_gain"] = .8
        card["R2-SUPPORT"].update(dff_snr_gain=.9, spike_correlation=.5)
        card["R3-SUPPORT"].update(abs_peak_shift=2, false_activity_rate=.2)
        self.store.report(1, dict(run=run, state="completed", scorecard=card))
        self.notebooks.ensure_synced(1)
        notebook = self.notebooks.get(1, 18, notebook_slug("calcium"))
        payload = notebook["payload"]
        self.assertFalse(payload["champions"])
        self.assertFalse(summarize(lab_recipes.FAMILIES[1], card)["highlights"])
        comp = payload["comparisons"][0]
        self.assertEqual(len(comp["recordings"]), 3)
        self.assertIn("1 of 3", payload["interpretation"][0])
        self.assertIn("1 of 3", payload["results"][0]["text"])
        templates = ui.templates(Path(__file__).resolve().parents[1] / "apps/issues/templates")
        html = templates.get_template("studio_notebook.html").render(notebook=notebook)
        for output in (html, notebook["content_markdown"]):
            self.assertEqual(output.count("Recording 1"), 1)
            self.assertIn("0.8 / 0.7 / 0.7", output)
            self.assertIn("lower spike correlation", output)
            self.assertIn("no clear SNR gain over both, larger peak shift, more silent false activity", output)

    def test_adaptation_verdict_by_arm_and_recording(self):
        from pathlib import Path
        from core import ui
        from core.chat.lab_scoring import ADAPT_ROWS

        run = self.store.request_run(1, lab_recipes.HELDOUT_ADAPT)
        card = {name: dict(dff_snr_gain=.9, abs_peak_shift=1, spike_correlation=.6, false_activity_rate=.05)
                for name in ADAPT_ROWS[:10]}
        for i in (1, 2):
            card[f"R{i}-Mean4"]["dff_snr_gain"] = .6
            card[f"R{i}-Median4"]["dff_snr_gain"] = .7
        card["R1-ZeroShotAnscombe"]["spike_correlation"] = .5
        card["R2-ZeroShotAnscombe"]["false_activity_rate"] = .1
        card["R2-SelfSupTarget"].update(dff_snr_gain=.7, abs_peak_shift=2)
        self.store.report(1, dict(run=run, state="completed", scorecard=card))
        self.notebooks.ensure_synced(1)
        notebook = self.notebooks.get(1, 18, notebook_slug("calcium"))
        payload = notebook["payload"]
        self.assertFalse(payload["champions"])
        self.assertIsNone(payload["attempts"][0]["score"])
        comp = payload["comparisons"][0]
        self.assertEqual([r["outcome"] for r in comp["recordings"]], [
            "Fail — lower spike correlation", "Pass", "Pass", "Fail — more silent false activity",
            "Fail — no clear SNR gain over both, larger peak shift", "Pass"])
        templates = ui.templates(Path(__file__).resolve().parents[1] / "apps/issues/templates")
        html = templates.get_template("studio_notebook.html").render(notebook=notebook)
        for output in (html, notebook["content_markdown"]):
            self.assertIn("ZeroShotAnscombe 0 of 2, SelfSupTarget 1 of 2, P4Finetune 2 of 2", output)
            self.assertIn("Recording 2 · P4Finetune", output)
            self.assertIn("0.9 / 0.6 / 0.7", output)
            self.assertIn("Fail — lower spike correlation", output)
            self.assertIn("16-frame gap", output)

    def test_hybrid_uses_each_recordings_controls_and_reports_pool_fallback(self):
        from pathlib import Path
        from core import ui
        from core.chat.lab_scoring import HYBRID_ROWS
        from apps.issues.lab_summary import summarize

        run = self.store.request_run(1, lab_recipes.HELDOUT_HYBRID)
        card = {name: dict(dff_snr_gain=.9, abs_peak_shift=1, spike_correlation=.6, false_activity_rate=.05)
                for name in HYBRID_ROWS[:10]}
        card["R1-PooledHybrid"]["pool_recordings"] = 0
        card["R1-Mean4"]["dff_snr_gain"] = .7
        card["R1-Median4"]["dff_snr_gain"] = .8
        card["R1-JumpL1Target"]["spike_correlation"] = .4
        card["R1-HybridLossTarget"]["false_activity_rate"] = .1
        card["R2-Mean4"]["abs_peak_shift"] = .5
        card["R2-HybridLossTarget"].update(dff_snr_gain=1, abs_peak_shift=.5)
        self.store.report(1, dict(run=run, state="completed", scorecard=card))
        self.notebooks.ensure_synced(1)
        notebook = self.notebooks.get(1, 18, notebook_slug("calcium"))
        payload = notebook["payload"]
        self.assertFalse(payload["champions"])
        self.assertIsNone(payload["attempts"][0]["score"])
        self.assertFalse(summarize(lab_recipes.FAMILIES[1], card)["highlights"])
        self.assertEqual([r["outcome"] for r in payload["comparisons"][0]["recordings"]], [
            "Fail — lower spike correlation", "Fail — more silent false activity", "Pass",
            "Fail — no clear SNR gain over both, larger peak shift", "Pass",
            "Fail — no clear SNR gain over both, larger peak shift"])
        templates = ui.templates(Path(__file__).resolve().parents[1] / "apps/issues/templates")
        html = templates.get_template("studio_notebook.html").render(notebook=notebook)
        for output in (html, notebook["content_markdown"]):
            self.assertIn("JumpL1Target 0 of 2, HybridLossTarget 1 of 2, PooledHybrid 1 of 2", output)
            self.assertIn("P4 alone before fine-tuning", output)
            self.assertIn("Recording 2 · HybridLossTarget", output)
            self.assertIn("0.9 / 0.7 / 0.8", output)
            self.assertIn("16-frame gap", output)

    def test_auto_generates_calcium_notebook_on_campaign_completion(self):
        cid, run_ids = self._run_calcium_campaign()
        nb = self.notebooks.get(1, 18, notebook_slug("calcium"))
        self.assertIsNotNone(nb)
        self.assertEqual(nb["status"], "verified")
        self.assertEqual(nb["status_label"], "Champion verified")

        p = nb["payload"]
        self.assertEqual(p["completed_count"], 4)
        self.assertEqual(p["failed_count"], 0)
        self.assertTrue(p["hypotheses"])
        self.assertTrue(p["methodology"])
        self.assertTrue(p["interpretation"])
        self.assertTrue(p["limitations"])
        self.assertTrue(p["recommendations"])
        self.assertEqual(len(p["comparisons"]), 4)
        self.assertTrue(p["charts"])
        self.assertEqual(p["charts"][0]["metric"], "dff_snr_gain")
        self.assertEqual(p["history"][0]["campaign_id"], cid)
        for rid in run_ids:
            self.assertIn(rid, nb["content_markdown"])
            self.assertIn(f"/lab#run-{rid}", json.dumps(p["history"]))
        # Privacy: no private path leaked from raw scorecard.
        self.assertNotIn("secret", nb["content_markdown"])
        self.assertNotIn("movie.tif", json.dumps(p))

        # Mirrored to project_artifacts for P18 without duplicates.
        artifacts = [dict(r) for r in self.db.get_project_artifacts(18)]
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]["artifact_type"], "research_notebook")
        self.assertEqual(artifacts[0]["slug"], "lab-notebook-calcium")

    def test_failed_kiwi_steps_documented_separately_and_never_marked_successful(self):
        cid, run_ids = self._run_kiwi_with_three_failures()
        nb = self.notebooks.get(1, 29, notebook_slug("ask"))
        self.assertIsNotNone(nb)
        self.assertEqual(nb["status"], "failed")
        self.assertIn("Failed", nb["status_label"])
        p = nb["payload"]
        self.assertEqual(p["champions"], [])
        self.assertEqual(p["completed_count"], 1)
        self.assertEqual(p["failed_count"], 3)
        self.assertEqual(len(p["comparisons"]), 1)
        self.assertEqual(p["comparisons"][0]["recipe"], "ask_cpu_floor")

        failed_by_recipe = {f["recipe"]: f for f in p["failed_runs"]}
        self.assertEqual(set(failed_by_recipe), {"ask_gpu_bakeoff", "ask_hybrid_sweep", "ask_qlora_sweep"})
        self.assertIn("127.0.0.1:11434", failed_by_recipe["ask_gpu_bakeoff"]["diagnosis"])
        self.assertIn("DIETER_KIWI_CASES", failed_by_recipe["ask_hybrid_sweep"]["diagnosis"])
        self.assertIn("DIETER_KIWI_BASE", failed_by_recipe["ask_qlora_sweep"]["diagnosis"])
        self.assertEqual(p["history"][0]["outcome_label"], "Partial (with failures)")
        self.assertEqual(p["history"][0]["campaign_id"], cid)
        for rid in run_ids[1:]:
            self.assertIn(rid, nb["content_markdown"])

    def test_repeated_campaigns_deduplicate_notebook_and_preserve_history(self):
        cid1, runs1 = self._run_calcium_campaign()
        self.now += 100
        cid2, runs2 = self._run_calcium_campaign()

        all_nbs = self.notebooks.list_for_project(1, 18)
        self.assertEqual(len(all_nbs), 1)
        artifacts = self.db.get_project_artifacts(18)
        self.assertEqual(len(artifacts), 1)

        history = all_nbs[0]["payload"]["history"]
        self.assertEqual([h["campaign_id"] for h in history], [cid2, cid1])
        self.assertEqual(all_nbs[0]["payload"]["completed_count"], 8)
        for rid in runs1 + runs2:
            self.assertIn(rid, all_nbs[0]["payload"]["synced_runs"])

    def test_private_legacy_artifact_is_a_link_until_edited(self):
        self._run_calcium_campaign()
        body = self.notebooks.get(1, 18, notebook_slug("calcium"))["content_markdown"]
        conn = self.db.conn
        conn.execute("UPDATE project_artifacts SET content_markdown=?", (body,))
        key = conn.execute("SELECT id FROM project_artifacts").fetchone()[0]
        self.assertIsNone(self.notebooks.artifact_link(2, key))
        self._run_calcium_campaign()
        self.notebooks.sync_all(1)
        self.assertEqual(key, self.notebooks.project_books(1, 18)[0]["artifact_id"])
        self.assertEqual(body, conn.execute("SELECT content_markdown FROM project_artifacts").fetchone()[0])
        conn.execute("UPDATE project_artifacts SET content_markdown='my edits'")
        self.assertIsNone(self.notebooks.artifact_link(1, key))
        self.assertNotIn("artifact_id", self.notebooks.project_books(1, 18)[0])

    def test_backfill_existing_completed_campaigns_is_idempotent(self):
        # Simulate pre-existing campaigns recorded before notebook_callback existed.
        legacy_store = LabStore(self.db, clock=lambda: self.now, cooldown_seconds=0, notebook_callback=None)
        cid = legacy_store.start_campaign(1, "calcium_autonomous_ladder", cooldown_seconds=0)["campaign_id"]
        for step in lab_recipes.CALCIUM:
            job = legacy_store.directive(1)["start"]
            legacy_store.report(1, {"run": job["run"], "state": "completed", "scorecard": CALCIUM_CARDS[step]})

        self.assertEqual(self.notebooks.list_for_user(1), [])
        self.assertEqual(self.notebooks.needs_sync(1), ["calcium"])

        created = self.notebooks.ensure_synced(1)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["project_id"], 18)
        self.assertEqual(created[0]["payload"]["history"][0]["campaign_id"], cid)
        # Second call is a no-op and creates no duplicates.
        self.assertEqual(self.notebooks.ensure_synced(1), [])
        self.assertEqual(len(self.notebooks.list_for_project(1, 18)), 1)

    def test_outbox_retries_when_notebook_callback_fails_once(self):
        attempts = []

        def flaky(owner, cid):
            attempts.append(cid)
            if len(attempts) == 1:
                raise RuntimeError("transient db lock")
            self.notebooks.sync_campaign(owner, cid)

        store = LabStore(self.db, clock=lambda: self.now, cooldown_seconds=0, notebook_callback=flaky)
        cid = store.start_campaign(1, "calcium_autonomous_ladder", cooldown_seconds=0)["campaign_id"]
        for step in lab_recipes.CALCIUM:
            job = store.directive(1)["start"]
            store.report(1, {"run": job["run"], "state": "completed", "scorecard": CALCIUM_CARDS[step]})
        self.assertEqual(len(attempts), 1)
        self.assertIsNone(self.notebooks.get(1, 18, notebook_slug("calcium")))
        # Next check-in retries pending_notebook delivery cleanly.
        store.directive(1)
        self.assertEqual(len(attempts), 2)
        self.assertIsNotNone(self.notebooks.get(1, 18, notebook_slug("calcium")))

    def test_notebook_pages_markdown_download_and_mcp_tool(self):
        cid, _ = self._run_calcium_campaign()
        self._run_kiwi_with_three_failures()

        app = FastAPI()
        app.include_router(assistant_routes.router)
        app.include_router(studio_routes.router)
        client = TestClient(app)

        with patch.object(assistant_routes, "_state", {"db": self.db, "board": None}), \
             patch.object(assistant_routes, "get_current_user_id", return_value=1), \
             patch.object(chat_routes, "_setup", {"db": self.db}), \
             patch.object(chat_routes, "_lab", {}), \
             patch.object(studio_routes, "admin", return_value=None), \
             patch.object(studio_routes, "_user_id", return_value=1), \
             patch.object(studio_connector, "_admin", return_value=None), \
             patch.object(studio_connector, "get_current_user_id", return_value=1):
            # Project notebook detail page (P18 Calcium) renders charts and links.
            resp = client.get("/projects/18/notebooks/lab-notebook-calcium")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("Calcium Imaging Denoiser Research Notebook", resp.text)
            self.assertIn("Champion verified", resp.text)
            self.assertIn("<svg", resp.text)
            self.assertIn(f"/lab#campaign-{cid}", resp.text)

            # Markdown download works cleanly.
            md_resp = client.get("/projects/18/notebooks/lab-notebook-calcium/notebook.md")
            self.assertEqual(md_resp.status_code, 200)
            self.assertIn("text/markdown", md_resp.headers["content-type"])
            self.assertIn("## Hypotheses", md_resp.text)
            self.assertIn("## Recommended Next Experiments", md_resp.text)

            # P29 Kiwi notebook documents failed steps separately without claiming success.
            kiwi_resp = client.get("/projects/29/notebooks/lab-notebook-ask")
            self.assertEqual(kiwi_resp.status_code, 200)
            self.assertIn("Failed · no eligible result", kiwi_resp.text)
            self.assertIn("127.0.0.1:11434", kiwi_resp.text)
            self.assertIn("DIETER_KIWI_CASES", kiwi_resp.text)
            self.assertIn("DIETER_KIWI_BASE", kiwi_resp.text)

            # Backfill endpoint on /lab is idempotent.
            bf = client.post("/lab/notebooks/backfill", follow_redirects=False)
            self.assertEqual(bf.status_code, 303)
            self.assertIn("Synced%202%20Research%20Notebooks", bf.headers["location"])

            # MCP tool returns both notebooks.
            tool_out = studio_connector.lab_notebooks_tool({})
            self.assertEqual({n["family"] for n in tool_out["notebooks"]}, {"calcium", "ask"})
            cal_only = studio_connector.lab_notebooks_tool({"family": "calcium"})
            self.assertEqual(len(cal_only["notebooks"]), 1)
            self.assertEqual(cal_only["notebooks"][0]["project_id"], 18)


if __name__ == "__main__":
    unittest.main()
