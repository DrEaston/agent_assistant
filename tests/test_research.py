"""Studio #477. Research uses the Lab admin gate and isolates each test's evidence."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from apps.assistant import routes as assistant
from apps.issues import routes as studio
from core import ui
from core.chat import lab_notebooks as books, lab_recipes, routes as chat
from core.chat.lab_store import LabStore
from tests.test_lab_notebooks import CALCIUM_CARDS, KIWI_FLOOR, ProjectFakeDb


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.db = ProjectFakeDb()
        self.addCleanup(self.db.conn.close)
        self.now = 1000
        self.lab = LabStore(self.db, clock=lambda: self.now)
        self.role = "admin"

        def require_admin(request):
            if self.role != "admin":
                raise HTTPException(403)

        app = FastAPI()

        @app.middleware("http")
        async def session(request, call_next):
            request.state.current_user = {"role": self.role}
            return await call_next(request)

        app.include_router(studio.router)
        app.include_router(assistant.router)
        self.client = TestClient(app)
        self.enterContext(patch.dict(studio._state, require_admin=require_admin))
        self.enterContext(patch.object(studio, "_user_id", return_value=1))
        self.enterContext(patch.object(chat, "_setup", {"db": self.db}))
        self.enterContext(patch.object(chat, "_lab", {}))
        self.enterContext(patch.object(chat, "_ask_companion_lanes", return_value="device"))
        self.enterContext(patch.object(assistant, "_state", {"db": self.db, "board": None}))
        self.enterContext(patch.object(assistant, "get_current_user_id", return_value=1))

    def attempt(self, rid, card=None, note="", owner=1):
        self.now += 10
        run = self.lab.request_run(owner, rid)
        self.lab.report(owner, dict(run=run, state="completed" if card else "failed", note=note, scorecard=card))
        return run

    def page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_empty_ladders_and_registry(self):
        self.assertEqual(set(books.RECIPE_META), set(lab_recipes.RECIPES))
        for track, ladder in (("kiwi", lab_recipes.KIWI), ("calcium", lab_recipes.CALCIUM)):
            page = self.page("/research/" + track)
            self.assertIn("<details", page)
            self.assertIn("Hypotheses", page)
            for rid in ladder:
                self.assertIn(books.test_url(rid), page)
        for rid in lab_recipes.RECIPES:
            self.assertIn(books.RECIPE_META[rid]["goal"], self.page(books.test_url(rid)))
        self.assertNotIn("ask_semantic_router", self.page("/research/kiwi"))
        with patch.dict(books.RECIPE_META, clear=True):
            self.assertIn("Local Semantic Router", self.page("/research/kiwi/ask_semantic_router"))

    def test_links_and_compatibility(self):
        self.attempt("ask_cpu_floor", KIWI_FLOOR)
        run = self.attempt("calcium_p4_cuda", CALCIUM_CARDS["calcium_p4_cuda"])
        home = self.page("/research")
        for label in ("Calcium Imaging Denoisers", "Kiwi Tool Routers", "Bertha", "Champions", "Sync from Lab"):
            self.assertIn(label, home)
        link = "/research/calcium/calcium_p4_cuda"
        self.assertIn(link, home)
        self.assertIn(link, self.page("/lab"))
        page = self.page(link)
        self.assertIn(run, page)
        self.assertIn("SUPPORT", page)
        self.assertIn('class="chart"', page)
        self.assertNotIn("ask_cpu_floor", page)
        self.assertIn("/research/calcium/notebook/notebook.md", self.page("/research/calcium"))
        old = self.page("/projects/18/notebooks")
        self.assertIn(link, old)
        self.assertIn("<summary>Hypotheses", old)
        self.assertIn(run, self.page("/projects/18/notebooks/lab-notebook-calcium/notebook.md"))

    def test_failed_retry_keeps_latest_comparison_and_only_its_own_evidence(self):
        other = self.attempt("ask_cpu_floor", KIWI_FLOOR)
        unrelated_failure = self.attempt("ask_gpu_bakeoff", note="crashed")
        rid = "ask_hybrid_sweep"
        foreign = self.attempt(rid, note="timeout", owner=2)
        first = self.attempt(rid, {"dev": {"args": .8}})
        older_failure = self.attempt(rid, note="missing")
        latest = self.attempt(rid, {"dev": {"args": .7, "prompt": "private"},
                                    "blind": {"args": .9}, "private": {"args": 1}})
        failed = self.attempt(rid, note="timeout")
        html = self.page("/research/kiwi/ask_hybrid_sweep")
        for label in ("Latest run · Failed", "Previous runs (1)", "Failure log (2)", "time limit",
                      "dev: 0.7", "blind: 0.9", first, older_failure, latest, failed):
            self.assertIn(label, html)
        for label in (other, unrelated_failure, foreign, "baseline: ", "dev: 0.8", "private", "127.0.0.1"):
            self.assertNotIn(label, html)
        payload = chat.lab_notebooks().current(1, "ask")["payload"]
        test = books.build_test_detail(payload, rid)
        self.assertEqual(.8, test["best_score"]["value"])
        self.assertEqual(.7, test["latest_score"]["value"])
        self.assertEqual({latest}, {chart["run_id"] for chart in test["charts"]})
        self.lab.request_run(1, rid)
        self.assertIn("Latest run · Queued", self.page(books.test_url(rid)))

    def test_alias_validation_and_admin_gate(self):
        for path in ("/research/other", "/research/kiwi/missing", "/research/calcium/ask_cpu_floor"):
            self.assertEqual(404, self.client.get(path).status_code)
        for suffix in ("", "/ask_cpu_floor"):
            response = self.client.get("/research/ask" + suffix, follow_redirects=False)
            self.assertEqual("/research/kiwi" + suffix, response.headers["location"])
        self.role = "member"
        for path in ("/research", "/research/kiwi", "/research/calcium/calcium_p4_cuda"):
            self.assertEqual(403, self.client.get(path).status_code)
        self.assertEqual(403, self.client.post("/research/sync").status_code)
        for suffix in ("", "/notebook.md"):
            path = "/projects/29/notebooks/lab-notebook-ask" + suffix
            self.assertEqual(403, self.client.get(path, follow_redirects=False).status_code)

    def test_existing_notebook_refresh_and_recovered_attempt(self):
        rid = "ask_hybrid_sweep"
        self.attempt(rid, note="missing")
        self.now -= 10  # Tied timestamps must respect insertion order.
        self.attempt(rid, note="timeout")
        html = self.page(books.test_url(rid))
        self.assertIn("time limit", html.split("Latest comparison")[0])
        winner = self.attempt(rid, {"dev": dict(args=.85, unwanted_read_rate=0, unwanted_write_rate=0, invalid=0)})
        self.attempt(rid, {"dev": {"args": .7}})
        chat.lab_notebooks().sync_all(1)
        self.db.conn.execute("UPDATE lab_notebooks SET payload_json=json_remove(payload_json, '$.attempts')")
        html = self.page("/research/kiwi")
        self.assertIn(f"/lab#run-{winner}", html)
        self.assertIn("85.0%", html)
        self.assertNotIn("Check the failure log for Hybrid Sweep", html)
        self.assertIn("Previous runs (1)", self.page(books.test_url(rid)))
        self.assertEqual(["ask"], chat.lab_notebooks().needs_sync(1))  # Reading never rewrites history.

    def test_empty_notebooks_and_access(self):
        home = self.page("/research")
        for track in ("kiwi", "calcium"):
            url = f"/research/{track}/notebook"
            self.assertIn(url, home)
            self.assertIn("No results yet", self.page(url))
            self.assertIn("No results yet", self.page(url + "/notebook.md"))
            self.assertIn("Full notebook", self.page("/research/" + track))
        self.assertIn("No comparable score yet", home)
        self.assertEqual(404, self.client.get("/research/nope/notebook").status_code)
        for suffix in ("", "/notebook.md"):
            with patch.object(ui, "is_pilot_scope", return_value=True):
                self.assertEqual(403, self.client.get(url + suffix).status_code)
        self.role = "member"
        self.assertEqual(403, self.client.get(url).status_code)
        self.assertEqual(403, self.client.get(url + "/notebook.md").status_code)

    def test_kiwi_recovery_and_latest_comparable_scores(self):
        self.attempt("ask_cpu_floor", KIWI_FLOOR)
        url = "/research/kiwi/notebook"
        self.assertIn("Only the lexical", self.page(url))
        failed = self.attempt("ask_qlora_sweep", note="missing")
        self.attempt("ask_gpu_bakeoff", {"a": {"args": .7}})
        self.attempt("ask_hybrid_sweep", {"dev": {"args": .72}, "blind": {"args": .6}})
        latest = self.attempt("ask_qlora_sweep", {"dev": {"args": .77, "clarify_recall": .4},
            "blind": {"args": .8, "unwanted_read_rate": .2, "p50_ms": 3500}, "unseen": {"args": .4}})
        self.now -= 100
        self.attempt("ask_qlora_sweep", {"dev": {"args": .1}})
        self.now += 200
        self.attempt("ask_qlora_sweep", note="timeout")
        store = chat.lab_notebooks()
        book = store.current(1, "ask")
        for surface in (self.page("/research/kiwi"), self.page(url), self.page(url + "/notebook.md")):
            for expected in ("4 of 4", "60.0% exact", "80.0% exact", "3.5 s", "Reduce unwanted reads",
                             "Test Hybrid + QLoRA", "Unseen"):
                self.assertIn(expected, surface)
            self.assertNotIn("Only the lexical", surface)
        self.assertNotIn("KIWI_BASE", str(book["payload"]["recommendations"]))
        self.assertIn(failed, book["content_markdown"])
        chart = next(c for c in book["payload"]["charts"] if c["metric"] == "ask-R")
        self.assertEqual(latest, chart["run_id"])
        self.assertEqual(.4, chart["bars"][0]["value"])
        self.attempt("ask_kiwi_cascade", {"blind": {"args": .7, "escalation_rate": .3}})
        html = self.page(url)
        self.assertIn("30.0% handoff", html)
        self.assertNotIn("Test Hybrid + QLoRA", html)

    def test_missing_metric_uses_last_source_and_keeps_windows_separate(self):
        rid = "ask_hybrid_sweep"
        old = self.attempt(rid, {"dev": {"args": .8, "clarify_recall": .9}})
        new = self.attempt(rid, {"dev": {"args": .7}, "blind": {"args": .6}})
        payload = chat.lab_notebooks().current(1, "ask")["payload"]
        self.assertEqual({"args": new, "ask-R": old}, {c["metric"]: c["run_id"] for c in payload["charts"]})
        self.assertIn("Observed on blind cases", self.page("/research"))
        for rid in ("calcium_p4_cuda", "calcium_context_sweep"):
            self.attempt(rid, CALCIUM_CARDS[rid])
        self.attempt("calcium_synthetic_cuda", {"SUPPORT": {"dff_snr_gain": .5},
            "Median4": {"dff_snr_gain": .5}, "ConvAttn": {"mse": 3}})
        payload = chat.lab_notebooks().current(1, "calcium")["payload"]
        self.assertEqual({"gap2", "gap16"}, {ch["window"] for ch in payload["champions"]})
        self.assertIn("SUPPORT, Median4", str(payload["interpretation"]))
        self.assertNotIn("exceeding", str(payload["interpretation"]))

    def test_snapshot_survives_missing_runs_and_edited_artifact(self):
        run = self.attempt("ask_cpu_floor", KIWI_FLOOR)
        foreign = self.attempt("ask_cpu_floor", KIWI_FLOOR, owner=2)
        store = chat.lab_notebooks()
        store.sync_all(1)
        db = self.db.conn
        self.assertEqual("[Full notebook](/research/kiwi/notebook)",
                         db.execute("SELECT content_markdown FROM project_artifacts").fetchone()[0])
        db.execute("UPDATE project_artifacts SET content_markdown='edited'")
        db.execute("DELETE FROM lab_runs WHERE id=?", (run,))
        self.attempt("ask_gpu_bakeoff", {"a": {"args": .6}})
        for _ in range(2):
            store.sync_all(1)
            html = self.page("/research/kiwi/notebook")
            self.assertIn("Saved snapshot", html)
            self.assertIn(run, html)
            self.assertNotIn(foreign, html)
            self.assertEqual("edited", db.execute("SELECT content_markdown FROM project_artifacts").fetchone()[0])
        db.execute("UPDATE projects SET user_id=2 WHERE id=29")
        self.assertEqual(404, self.client.get("/projects/29/notebooks/lab-notebook-ask").status_code)

    def test_sync_only_redirects_to_workspace_pages(self):
        self.attempt("ask_cpu_floor", KIWI_FLOOR)
        for path in ("/research/kiwi", "/research/kiwi/ask_cpu_floor", "//example.org", "/research/../lab",
                     "/research/kiwi/calcium_p4_cuda", "/research-other"):
            response = self.client.post("/research/sync", data={"next": path}, follow_redirects=False)
            self.assertEqual(303, response.status_code)
            expected = path if path in ("/research/kiwi", "/research/kiwi/ask_cpu_floor") else "/research"
            self.assertEqual(expected, response.headers["location"])
        self.assertEqual(1, len(chat.lab_notebooks().list_for_user(1)))

    def test_dock_requires_admin_outside_pilot_scope(self):
        dock = ui.templates().get_template("dock.html")
        link = 'href="/research" data-app="research"'
        admin = SimpleNamespace(state=SimpleNamespace(current_user={"role": "admin"}))
        member = SimpleNamespace(state=SimpleNamespace(current_user={"role": "member"}))
        self.assertIn(link, dock.render(request=admin))
        self.assertNotIn(link, dock.render(request=member))
        self.assertNotIn(link, dock.render())
        token = ui.admin_navigation.set(True)
        self.addCleanup(ui.admin_navigation.reset, token)
        self.assertIn(link, dock.render())
        pilot = ui.set_visible_apps(["kitchen"])
        self.addCleanup(ui.reset_visible_apps, pilot)
        self.assertNotIn(link, dock.render(request=admin))
        self.assertNotIn(link, dock.render())
