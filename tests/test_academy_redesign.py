import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.academy import presentation, routes
from apps.academy.store import AcademyStore
from core import ui as core_ui
from database import Database, reset_current_user_id, set_current_user_id

TEMPLATES = Path(__file__).resolve().parent.parent / "apps" / "academy" / "templates"
LESSON = ("SSRF lets an attacker reach internal services. The server fetches a URL it was given. "
          "That can expose cloud credentials.\n\nSteps:\n\n- Find the fetcher\n- Block private ranges\n\n"
          "```\ncurl http://169.254.169.254/\n```\n\nNever run this against systems you do not own.")


def accepted(store, skill_id, key, structured=None, lesson=LESSON):
    finding = {"id": key, "version": 1, "review_status": "accepted", "lesson": lesson,
               "challenge": "Explain the trace.", "simulation": "Synthetic trace.", "sources": ["reviewed:1"]}
    if structured is not None:
        finding["structured"] = structured
    quest = store.propose_quest(skill_id, finding, "builder")
    store.review_quest(quest["id"], "reviewer")
    return quest


class AcademyRedesignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False); tmp.close()
        self.db = Database(tmp.name); self.db.init()
        self.db.create_user("a@example.test", "A", "hash", role="admin"); self.db.create_user("b@example.test", "B", "hash")
        self.uid = self.db.get_user_by_email("a@example.test")["id"]; self.other = self.db.get_user_by_email("b@example.test")["id"]
        self.token = set_current_user_id(self.uid)
        self.store = AcademyStore(self.db)
        self.campaign = self.store.create_campaign(self.uid, "p1", "Security for AI-Coded Systems", "deep")
        cid = self.campaign["id"]
        self.a = self.store.add_skill(cid, "a", "Fetchers", "Explain SSRF")
        self.b = self.store.add_skill(cid, "b", "Defenses", "Block it", ["a"])
        accepted(self.store, self.a["id"], "a"); accepted(self.store, self.b["id"], "b")
        env = core_ui.templates(str(TEMPLATES))
        env.globals.setdefault("current_app_shell", lambda: None)
        routes.configure(self.db, env)
        app = FastAPI(); app.include_router(routes.router)
        self.client = TestClient(app, raise_server_exceptions=True)

    def tearDown(self):
        reset_current_user_id(self.token)

    # ---- store ----
    def test_columns_added_once_to_old_database_without_touching_rows(self):
        conn = self.db.connect()
        conn.executescript("DROP TABLE academy_quests; CREATE TABLE academy_quests (id INTEGER PRIMARY KEY, skill_id INTEGER NOT NULL, finding_id TEXT NOT NULL, finding_version TEXT NOT NULL, lesson TEXT NOT NULL, challenge TEXT NOT NULL, simulation TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', proposer TEXT NOT NULL, reviewer TEXT NOT NULL DEFAULT '', disposition TEXT NOT NULL DEFAULT 'proposed', UNIQUE(skill_id, finding_id, finding_version)); INSERT INTO academy_quests(skill_id,finding_id,finding_version,lesson,challenge,simulation,proposer,disposition) VALUES(1,'x','1','old lesson','c','s','p','accepted');")
        for _ in range(2):
            fresh = AcademyStore(self.db); fresh._conn()
        row = fresh._conn().execute("SELECT * FROM academy_quests").fetchone()
        self.assertEqual(("old lesson", "{}"), (row["lesson"], row["structured_json"]))

    def test_structured_content_drops_malformed_parts(self):
        clean = AcademyStore.clean_structured({"terms": [{"term": "X", "plain": "y"}, {"term": 3}], "slides": "no",
                                               "check": {"question": "q", "options": ["a", "b"], "answer": 5}, "hints": ["h", 4]})
        self.assertEqual({"terms": [{"term": "X", "plain": "y"}], "hints": ["h"]}, clean)

    def test_evidence_requires_own_available_accepted_chapter(self):
        cid = self.campaign["id"]
        self.assertIsNone(self.store.record_learner_evidence(self.uid, cid, self.b["id"], "challenge", "x"))  # locked
        self.assertIsNone(self.store.record_learner_evidence(self.other, cid, self.a["id"], "challenge", "x"))  # foreign
        other = self.store.create_campaign(self.uid, "p2", "Other"); foreign = self.store.add_skill(other["id"], "z", "Z", "z")
        self.assertIsNone(self.store.record_learner_evidence(self.uid, cid, foreign["id"], "challenge", "x"))  # mismatched
        self.assertIsNone(self.store.record_learner_evidence(self.uid, other["id"], foreign["id"], "challenge", "x"))  # no accepted quest
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM academy_evidence").fetchone()[0])

    # ---- presentation ----
    def test_lesson_view_splits_keeps_code_and_defines_terms(self):
        view = presentation.lesson_view(self.store.campaign(self.uid, self.campaign["id"])["skills"][0])
        self.assertGreater(len(view["slides"]), 1)
        kinds = [k for s in view["slides"] for k, _ in s["blocks"]]
        self.assertIn("code", kinds); self.assertIn("list", kinds)
        self.assertIn("SSRF", [t["term"] for t in view["terms"]])
        self.assertTrue(view["hints"]); self.assertIsNone(view["check"]); self.assertTrue(view["fallback_check"])

    def test_chapters_follow_prerequisites_and_track_is_inferred(self):
        campaign = self.store.campaign(self.uid, self.campaign["id"])
        self.assertEqual(["a", "b"], [c["skill"]["skill_key"] for c in presentation.ordered_chapters(campaign)])
        self.assertEqual("AI Security & Safety", presentation.track_for(campaign))
        self.assertEqual("Other", presentation.track_for({"title": "Cooking", "skills": []}))

    def test_cycle_does_not_unlock_or_hang(self):
        c = self.store.create_campaign(self.uid, "cyc", "Loop"); cid = c["id"]
        self.store.add_skill(cid, "x", "X", "x", ["y"]); self.store.add_skill(cid, "y", "Y", "y", ["x"])
        campaign = self.store.campaign(self.uid, cid)
        self.assertEqual(2, len(presentation.ordered_chapters(campaign)))
        self.assertFalse(any(s["available"] for s in campaign["skills"]))

    def test_resume_picks_first_available_and_completed_has_none(self):
        campaign = self.store.campaign(self.uid, self.campaign["id"])
        self.assertEqual(self.a["id"], presentation.resume_target(campaign)["id"])
        for key, sid in (("a", self.a["id"]), ("b", self.b["id"])):
            ev = self.store.record_evidence(sid, "learner", str(self.uid), "challenge", "ans"); self.store.assess(ev, "rev", 2, "ok")
        done = presentation.summarize(self.store.campaign(self.uid, self.campaign["id"]))
        self.assertTrue(done["complete"]); self.assertIsNone(done["resume"])

    def test_catalog_empty_campaign(self):
        empty = self.store.create_campaign(self.uid, "e", "Empty"); data = presentation.catalog([self.store.campaign(self.uid, empty["id"])])
        self.assertEqual(0, data["cards"][0]["chapters"]); self.assertIsNone(data["continue"])

    # ---- pages ----
    def test_pages_render_and_legacy_links_redirect(self):
        cid = self.campaign["id"]
        self.assertIn("Continue learning", self.client.get("/academy").text)
        page = self.client.get(f"/academy/{cid}"); self.assertIn("Mission brief", page.text)
        self.assertIn('<option value="deep" selected>', page.text)
        chap = self.client.get(f"/academy/{cid}/chapter/{self.a['id']}?hint=2&simulation=1")
        self.assertEqual(200, chap.status_code); self.assertIn("Hint 2", chap.text); self.assertIn("Simulation", chap.text)
        self.assertEqual(403, self.client.get(f"/academy/{cid}/chapter/{self.b['id']}").status_code)
        old = self.client.get(f"/apps/academy/{cid}/quest/{self.a['id']}?hint=1", follow_redirects=False)
        self.assertEqual(f"/academy/{cid}/chapter/{self.a['id']}?hint=1", old.headers["location"])
        self.assertEqual("/academy", self.client.get("/apps/academy", follow_redirects=False).headers["location"])

    def test_evidence_posts_write_once_and_review_shows_assessment(self):
        cid, sid = self.campaign["id"], self.a["id"]
        for path in (f"/academy/{cid}/chapter/{sid}/evidence", f"/apps/academy/{cid}/quest/{sid}/evidence"):
            r = self.client.post(path, data={"answer": "My <b>answer</b>", "hints": "1"}, follow_redirects=False)
            self.assertEqual(303, r.status_code); self.assertIn(f"/academy/{cid}/review/", r.headers["location"])
        self.assertEqual(403, self.client.post(f"/academy/{cid}/chapter/{self.b['id']}/evidence", data={"answer": "x"}).status_code)
        self.assertEqual(2, self.db.connect().execute("SELECT COUNT(*) FROM academy_evidence").fetchone()[0])
        eid = int(r.headers["location"].rsplit("/", 1)[1])
        self.assertNotIn("<b>answer", self.client.get(r.headers["location"]).text)
        self.store.assess(eid, "rev", 2, "ok", rubric_results={"clarity": "met"}, misconceptions=["m1"], review_on="2027-02-01")
        text = self.client.get(f"/academy/{cid}/review/{eid}").text
        for needle in ("clarity", "m1", "2027-02-01"): self.assertIn(needle, text)
        self.assertEqual(404, self.client.get(f"/academy/{cid + 99}/review/{eid}").status_code)

    def test_authored_check_and_unsafe_markup_are_escaped(self):
        c = self.store.create_campaign(self.uid, "s", "Systems"); sk = self.store.add_skill(c["id"], "k", "<script>x</script>", "g")
        accepted(self.store, sk["id"], "k", {"check": {"question": "Q?", "options": ["a", "b"], "answer": 1, "explanation": "because"}}, lesson="<img src=x onerror=1> hello.")
        text = self.client.get(f"/academy/{c['id']}/chapter/{sk['id']}").text
        self.assertNotIn("<script>x</script>", text); self.assertNotIn("<img src=x", text)
        self.assertIn('data-answer="1"', text)

    def test_plain_chapter_shows_example_and_practice_before_evidence(self):
        cid = self.campaign["id"]
        sk = self.store.add_skill(cid, "plain", "Samples", "Compare the counts.")
        accepted(self.store, sk["id"], "plain", lesson="Compare the samples in pairs.")
        page = self.client.get(f"/academy/{cid}/chapter/{sk['id']}?hint=3")
        self.assertEqual(page.status_code, 200)
        html = page.text
        self.assertIn('class="academy-diagram"', html)
        self.assertIn('class="academy-contrast"', html)
        self.assertIn("Chapter goal", html)
        self.assertNotIn("What stops it", html)
        self.assertIn("Hint 3 of 3", html)
        self.assertLess(html.index("Quick check"), html.index('name="answer"'))
        self.assertEqual(0, self.db.connect().execute("SELECT COUNT(*) FROM academy_evidence").fetchone()[0])

    def test_connector_urls_and_manifest_use_clean_links(self):
        from apps.academy.manifest import APP
        self.assertEqual("/academy", APP["home_url"])


if __name__ == "__main__":
    unittest.main()
