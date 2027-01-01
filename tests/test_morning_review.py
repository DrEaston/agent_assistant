import json
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api
from apps.launcher import today
from apps.issues import routes
from apps.issues.store import StudioStore
from database import Database, reset_current_user_id, set_current_user_id


class MorningReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "morning.db"))
        self.db.init()
        self.store = StudioStore(self.db)
        self.store._conn()
        self.db.connect().execute("""CREATE TABLE dieter_chat_builds (
            id INTEGER PRIMARY KEY, user_id INTEGER, report_id INTEGER, pull_request INTEGER, status TEXT,
            outcome TEXT, updated_at REAL, area TEXT, request TEXT, project_id INTEGER, chat_id INTEGER,
            created_at REAL)""")
        self.db.connect().execute("""CREATE TABLE IF NOT EXISTS dieter_chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, user_id INTEGER, role TEXT, text TEXT,
            private INTEGER DEFAULT 0, at REAL)""")
        self.db._commit()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.token = set_current_user_id(7)

    def tearDown(self):
        reset_current_user_id(self.token)
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def report(self, title, area):
        return self.db.add_app_feedback_report(title=title, area=area, page_url="/", page_title="",
                                               reporter_name="", reporter_email="", raw_feedback=title)

    def build(self, report_id, area, when=None):
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (id,user_id,report_id,pull_request,status,outcome,updated_at,area,request) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (report_id, 7, report_id, 700 + report_id, "done", "Shipped the smaller mobile layout.",
             when or time.time(), area, "Build it"))
        self.db._commit()

    def test_admin_tabs_even_when_quiet_and_both_routes_guarded(self):
        def home(studio, morning):
            return today.render(user_name="", now=datetime.now(), studio=studio, morning=morning).body.decode()

        quiet = home({}, self.store.morning_ready(7))
        self.assertIn('href="/morning"', quiet)
        self.assertNotIn("Morning review ready", quiet)
        self.build(self.report("Meal cards", "Kitchen"), "Kitchen")
        ready = self.store.morning_ready(7)
        self.assertEqual(ready["decisions"], 0)
        self.assertIn("Morning review ready", home({}, ready))
        self.assertNotIn("/morning", home(None, ready))

        def deny(request):
            raise HTTPException(403)
        routes.configure(self.db, deny, day_ahead=lambda: self.fail("private data loaded"))
        for url in ("/morning", "/apps/issues/morning"):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_recent_lab_and_older_fallback_are_owner_scoped(self):
        from core.chat.lab_store import SCHEMA
        conn = self.db.connect()
        conn.execute(SCHEMA)
        conn.execute("CREATE TABLE lab_backup_status(user_id, run, status, shortfall)")
        conn.execute("INSERT INTO lab_backup_status VALUES(7,'new','verified',0)")
        card = {f"R{i}-{model}": dict(dff_snr_gain=gain, spike_correlation=.8,
                false_activity_rate=0, abs_peak_shift=0) for i in (1, 2)
                for model, gain in (("SUPPORT", 2), ("Mean4", 1), ("Median4", 1))}
        now = time.time()
        conn.executemany("INSERT INTO lab_runs(id,user_id,state,recipe,scorecard,finished_at) VALUES(?,?,?,?,?,?)", [
            ("old", 7, "completed", "calcium_heldout_k8", json.dumps(card), now - 180000),
            ("other", 8, "completed", "ask_qlora_sweep", "{}", now),
            ("failed", 7, "failed", "ask_qlora_sweep", "{}", now)])
        self.assertFalse(self.store.morning_ready(7)["ready"])
        scores = {"dev": {"args": .91}, "blind": {"args": .84, "p50_ms": 33, "escalation_rate": .1},
                  "unseen": {"args": .7, "unwanted_read_rate": .2, "unwanted_write_rate": 0}}
        conn.execute("INSERT INTO lab_runs(id,user_id,state,recipe,scorecard,finished_at) "
                     "VALUES('new',7,'completed','ask_kiwi_cascade',?,?)", (json.dumps(scores), now))
        self.db._commit()
        ready = self.store.morning_ready(7)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["lab_runs"], 1)
        self.assertIn("1 Lab run", today.render(user_name="", now=datetime.now(), studio={}, morning=ready).body.decode())
        page = self.client.get("/morning").text
        for value in ("Lab &amp; Models", "blind exact 84.0%", "p50 33 ms", "unwanted reads 20.0%",
                      "blind vs dev -7.0 pp", "escalation 10.0%", "Verified", "/lab#run-new", "/research/kiwi/notebook",
                      "2 of 2", "spike correlation 0.8", "/research/calcium/notebook"):
            self.assertIn(value, page)
        for value in ("data pulse", "/lab#run-other", "/lab#run-failed"):
            self.assertNotIn(value, page)

    def test_routine_work_collapses_and_open_pr_stays_visible(self):
        for title in ("Worker retry", "Internal plumbing", "Menu preview"):
            self.build(self.report(title, "Assistant"), "Assistant")
        self.db.connect().execute("UPDATE dieter_chat_builds SET pull_request=NULL,outcome='' WHERE id=1")
        self.db.connect().execute("UPDATE dieter_chat_builds SET pull_request=NULL WHERE id=3")
        self.db._commit()
        page = self.client.get("/morning").text
        before, after = page.split("Under the hood (1)")
        self.assertIn("Internal plumbing", before)
        self.assertIn("Menu preview", before)
        self.assertIn("Worker retry", after)
        self.assertNotIn("Finished without a written summary", page)

    def test_day_ahead_and_ready_chapter(self):
        conn = self.db.connect()
        conn.executescript("""
            CREATE TABLE academy_campaigns(id,user_id,title,status);
            CREATE TABLE academy_skills(id,campaign_id,title,skill_key,mastery,target_mastery,prerequisites);
            CREATE TABLE academy_quests(skill_id,disposition);
            INSERT INTO academy_campaigns VALUES(3,7,'Geometry','active');
            INSERT INTO academy_skills VALUES(4,3,'Lines','lines',2,2,'[]'),(5,3,'Angles','angles',1,2,'["lines"]');
            INSERT INTO academy_quests VALUES(5,'accepted');
            CREATE TABLE tr_sessions(id,user_id,day,slot,kind,miles,title);
            INSERT INTO tr_sessions VALUES(1,7,'2027-01-01','','easy',4,'Easy run'),
                                          (2,8,'2027-01-01','','easy',9,'Other run');
        """)
        conn.execute("ALTER TABLE academy_campaigns ADD COLUMN summary TEXT")
        routes.configure(self.db, lambda request: None, day_ahead=api.morning_day_ahead)
        with patch.object(api, "db", self.db), patch.object(api, "app_today", return_value=date(2027, 1, 1)), \
             patch.object(api, "planned_meal_rows", return_value=[dict(title="Soup")]), \
             patch.object(api.shopping, "active_summaries", return_value=[dict(id=1, left=3)]):
            page = self.client.get("/apps/issues/morning").text
        for value in ("Angles", "Geometry", "Mastery 1/2", "/academy/3/chapter/5", "Continue",
                      "4 mi planned this week", "Easy run", "Soup", "3 left"):
            self.assertIn(value, page)
        self.assertNotIn("Other run", page)
        self.assertIn("No session today", api.training_summary(conn, 7, date(2027, 1, 2)))

    def test_groups_recent_work_and_has_empty_state(self):
        empty = self.store.morning_review(7)
        self.assertEqual((empty["groups"], empty["checkins"]), ([], []))
        kitchen = self.report("Recipe cards", "Kitchen / Recipes")
        trainer = self.report("Training summary", "Trainer")
        self.build(kitchen, "Kitchen / Recipes")
        self.build(trainer, "Trainer")
        morning = self.store.morning_review(7)
        self.assertEqual([group["name"] for group in morning["groups"]], ["Kitchen", "Trainer"])
        self.assertEqual(len(morning["items"]), 2)

    def test_checked_prompt_stays_hidden_until_newer_build(self):
        report = self.report("Recipe cards", "Kitchen / Recipes")
        self.build(report, "Kitchen / Recipes", 1000)
        prompt = self.store.morning_review(7, now=1100)["checkins"][0]
        self.store.check_morning_prompt(7, prompt["key"], prompt["version"])
        self.assertEqual(self.store.morning_review(7, now=1100)["checkins"], [])
        self.db.connect().execute("UPDATE dieter_chat_builds SET updated_at=1050 WHERE id=?", (report,))
        self.db._commit()
        self.assertEqual(len(self.store.morning_review(7, now=1100)["checkins"]), 1)

    def test_route_renders_and_checked_action_redirects(self):
        report = self.report("Studio polish", "Build system")
        self.build(report, "Build system")
        page = self.client.get("/apps/issues/morning")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Morning review", page.text)
        self.assertIn("Studio polish", page.text)
        response = self.client.post("/apps/issues/morning/checked", data={"key": "studio-security", "version": "1"}, follow_redirects=False)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/apps/issues/morning"))

    PROMPT = "Work on project #31: read the project in this file (\"project\"), take its next action, and work it"

    def project_run(self, build_id, project_id, chat_id, reply=None, status="replied", start=None):
        start = start if start is not None else time.time() - 60
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (id,user_id,report_id,pull_request,status,outcome,updated_at,area,request,"
            "project_id,chat_id,created_at) VALUES (?,?,NULL,NULL,?,'',?,'',?,?,?,?)",
            (build_id, 7, status, start + 30, self.PROMPT, project_id, chat_id, start))
        messages = [(chat_id, 7, "assistant", "Claude and Codex are working in parallel; this one goes to Codex.", start + 1)]
        if reply:
            messages.append((chat_id, 7, "assistant", reply, start + 20))
        self.db.connect().executemany(
            "INSERT INTO dieter_chat_messages (chat_id,user_id,role,text,at) VALUES (?,?,?,?,?)", messages)
        self.db._commit()

    def _insert_project(self, name):
        cur = self.db.connect().execute("INSERT INTO projects (name, status, user_id) VALUES (?, 'active', 7)", (name,))
        self.db._commit()
        return cur.lastrowid

    def test_repeated_project_runs_make_one_named_card_with_the_reply_not_the_prompt(self):
        pid = self._insert_project("AI Safety Research")
        base = time.time() - 3000
        for n in range(3):
            self.project_run(900 + n, pid, 332, reply="**Verification is blocked.** The drill script is missing here. "
                             "See [the plan](https://x.test/p). Should action #281 run in the main repository?",
                             start=base + n * 600)
        morning = self.store.morning_review(7)
        self.assertEqual(len(morning["items"]), 1)
        item = morning["items"][0]
        self.assertEqual(item["title"], "AI Safety Research")
        self.assertEqual(item["headline"], "Verification is blocked.")
        self.assertEqual(item["detail"], "Asks: Should action #281 run in the main repository?")
        self.assertEqual((item["state"], item["runs"]), ("Needs your answer", "3 runs in the last day"))
        self.assertNotIn("Work on project", item["headline"] + item["detail"])
        self.assertEqual(item["live_url"], f"/projects/{pid}")
        self.assertEqual(self.store.morning_ready(7)["changes"], 1)
        page = self.client.get("/apps/issues/morning").text
        self.assertEqual(page.count("AI Safety Research"), 2)  # the card and its check-in
        self.assertNotIn("Work on project", page)

    def test_failed_run_with_no_reply_says_so_and_long_replies_cut_at_a_word(self):
        pid = self._insert_project("Kiwi")
        self.project_run(950, pid, 351, status="failed")
        other = self._insert_project("Calcium")
        self.project_run(951, other, 352, reply="word " * 100)
        items = {i["title"]: i for i in self.store.morning_review(7)["items"]}
        self.assertEqual((items["Kiwi"]["state"], items["Kiwi"]["headline"]), ("Didn't finish", "This run didn't finish."))
        headline = items["Calcium"]["headline"]
        self.assertTrue(headline.endswith("word…"))
        self.assertLessEqual(len(headline), 161)
        self.assertEqual([i["title"] for i in self.store.morning_review(7)["items"]], ["Kiwi", "Calcium"])

    def test_reports_that_ran_twice_show_once(self):
        report = self.report("Backup lanes", "Build system")
        self.build(report, "Build system", time.time() - 100)
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (id,user_id,report_id,pull_request,status,outcome,updated_at,area,request) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (report + 500, 7, report, None, "replied", "Same reply again.",
                                           time.time(), "Build system", "Build it"))
        self.db._commit()
        items = self.store.morning_review(7)["items"]
        self.assertEqual([i["title"] for i in items], ["Backup lanes"])
        self.assertEqual((items[0]["headline"], items[0]["runs"]), ("Same reply again.", "2 runs in the last day"))

    def test_merged_report_reads_as_news_with_what_it_means(self):
        report = self.report("Backup lanes", "Build system")
        self.db.connect().execute("ALTER TABLE dieter_chat_builds ADD COLUMN github_pr_state TEXT")
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (id,user_id,report_id,pull_request,status,outcome,updated_at,area,request,"
            "github_pr_state) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (report, 7, report, 1071, "replied", "Bertha can now run Claude builds. Codex keeps the GPU work, and "
             "Claude picks up the rest when Codex is busy.", time.time(), "Build system", "Build it", "merged"))
        self.db._commit()
        item = self.store.morning_review(7)["items"][0]
        self.assertEqual((item["state"], item["tone"]), ("Merged", "ok"))
        self.assertEqual(item["headline"], "Bertha can now run Claude builds.")
        self.assertEqual(item["detail"], "Codex keeps the GPU work, and Claude picks up the rest when Codex is busy.")
        page = self.client.get("/apps/issues/morning").text
        for section in ("Needs you", "Highlights", "In flight", "Next in Academy"):
            self.assertIn(section, page)
        self.assertIn("Merged", page)
        self.assertIn("Bertha can now run Claude builds.", page)


    def test_in_flight_and_learn_sections_use_live_data(self):
        pid = self._insert_project("Kiwi")
        self.db.connect().execute(
            "INSERT INTO dieter_chat_builds (id,user_id,report_id,status,outcome,updated_at,area,request,project_id,"
            "created_at) VALUES (990,7,NULL,'working','',?,'', ?, ?, ?)", (time.time(), self.PROMPT, pid, time.time()))
        self.db.connect().execute("CREATE TABLE IF NOT EXISTS academy_campaigns (id INTEGER PRIMARY KEY, user_id INTEGER, "
                                  "title TEXT, status TEXT, summary TEXT)")
        self.db.connect().execute("INSERT INTO academy_campaigns VALUES (3, 7, 'Model 1: denoiser', 'draft', '')")
        self.db._commit()
        morning = self.store.morning_review(7)
        self.assertEqual([(i["title"], i["state"]) for i in morning["in_flight"]], [("Kiwi", "Building now")])
        self.assertEqual(morning["learn"][0], {"title": "Model 1: denoiser", "detail": "Academy campaign",
                                               "url": "/academy/3"})
        page = self.client.get("/apps/issues/morning").text
        self.assertIn("Model 1: denoiser", page)
        self.assertNotIn("Work on project", page)


if __name__ == "__main__":
    unittest.main()
