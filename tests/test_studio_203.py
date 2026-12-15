"""Research and review records (Studio #203 phase 2): tasks, findings, independent reviews. Made-up data only."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.connector.tools import ToolError, connector_app
from core.coordination import research_connector
from core.coordination.info_requests import InfoRequests
from core.coordination.research import ResearchRecords, task_key
from core.coordination.store import Invalid, Refused
from database import Database, reset_current_user_id, set_current_user_id

CLAIMS = [
    {"text": "Tool A reads live data.", "label": "verified_source", "source": "https://example.com/a",
     "read_on": "2026-12-13", "confidence": "high"},
    {"text": "Tool B needs a paid licence.", "label": "verified_source", "source": "https://example.com/b",
     "read_on": "2026-12-13", "confidence": "medium"},
    {"text": "He already owns a cable for tool A.", "label": "user_statement", "source": "project notes",
     "read_on": "2026-12-13", "confidence": "high"},
    {"text": "Tool A is the better first step.", "label": "agent_inference", "source": "claims 1-3",
     "read_on": "2026-12-13", "confidence": "medium"},
]
COST = {"tool_calls": 12, "minutes": 6.5}
RECHECKS = [{"claim": 1, "holds": "yes", "note": "Product page lists live data."},
            {"claim": 2, "holds": "yes", "note": "Pricing page shows a licence."},
            {"claim": 4, "holds": "partly", "note": "Follows from 1-3; B's free tier wasn't considered."}]
COUNTER = {"query": "tool A live data problems", "result": "One forum report of a dropout; nothing systematic."}


class _Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "research.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        self.now = [1000.0]
        self.requests = InfoRequests(self.db, clock=lambda: self.now[0])
        self.research = ResearchRecords(self.requests)
        conn = self.db.connect()
        conn.execute("INSERT INTO projects (name) VALUES ('Synthetic garage project')")
        conn.commit()
        self.pid = conn.execute("SELECT id FROM projects WHERE name='Synthetic garage project'").fetchone()["id"]

    def tearDown(self):
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def notes(self):
        return [row["content"] for row in self.db.connect().execute(
            "SELECT content FROM notes WHERE project_id=? ORDER BY id", (self.pid,))]

    def task(self, action="Compare diagnostic tools A and B"):
        task, _ = self.research.create_task("chatgpt", self.pid, action)
        return task

    def researched(self, worker="duet-1"):
        task = self.task()
        self.requests.claim(task["id"], "duet", worker)
        self.research.submit_finding(task["id"], "duet", worker, "Tool A fits; B needs a licence.", CLAIMS,
                                     "Prices are a snapshot; B's free tier unchecked.", COST)
        return task

    def review(self, task, disposition="accept", role="chatgpt", worker="chatgpt-audit", **extra):
        fields = dict(disposition=disposition, reason="Sources hold.", rechecks=RECHECKS, counter_search=COUNTER,
                      constraints_checked="No purchases, no vehicle changes; no earlier finding on this.",
                      cost={"tool_calls": 5, "minutes": 3})
        fields.update(extra)
        return self.research.review(task["id"], role, worker, **fields)


class Studio203ResearchRecordTests(_Setup):
    def test_studio_203_one_task_per_project_action(self):
        first, created = self.research.create_task("chatgpt", self.pid, "Compare diagnostic tools A and B")
        again, created_again = self.research.create_task("claude", self.pid, "  compare DIAGNOSTIC tools a and b ")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(first["task_kind"], "research")
        self.assertEqual(first["task_key"], task_key(self.pid, "compare diagnostic tools a and b"))
        other, created_other = self.research.create_task("chatgpt", self.pid, "Plan the bookshelf")
        self.assertTrue(created_other)
        self.assertNotEqual(other["id"], first["id"])
        with self.assertRaises(Invalid):
            self.research.create_task("chatgpt", 9999, "Anything")
        with self.assertRaises(Invalid):
            self.research.create_task("chatgpt", self.pid, "   ")

    def test_studio_203_a_finding_needs_sourced_dated_labelled_claims_and_a_claim(self):
        task = self.task()
        with self.assertRaises(Refused):  # not claimed yet
            self.research.submit_finding(task["id"], "duet", "duet-1", "x", CLAIMS, "y", COST)
        self.requests.claim(task["id"], "duet", "duet-1")
        bad = [dict(CLAIMS[0], source=""), dict(CLAIMS[0], read_on="Dec 13"), dict(CLAIMS[0], label="guess"),
               dict(CLAIMS[0], confidence="sure")]
        for claim in bad:
            with self.assertRaises(Invalid):
                self.research.submit_finding(task["id"], "duet", "duet-1", "x", [claim], "y", COST)
        with self.assertRaises(Invalid):  # uncertainty is required
            self.research.submit_finding(task["id"], "duet", "duet-1", "x", CLAIMS, "", COST)
        with self.assertRaises(Invalid):  # cost is required
            self.research.submit_finding(task["id"], "duet", "duet-1", "x", CLAIMS, "y", {"minutes": 2})
        with self.assertRaises(Refused):  # another worker can't answer a claimed task
            self.research.submit_finding(task["id"], "duet", "duet-2", "x", CLAIMS, "y", COST)
        out = self.research.submit_finding(task["id"], "duet", "duet-1", "Tool A fits.", CLAIMS, "B unchecked.", COST,
                                           open_questions=["Does B have a free tier?"])
        self.assertEqual(out["task"]["status"], "in_review")
        finding = out["findings"][0]
        self.assertEqual(finding["note_recorded"], 0)
        self.assertEqual(finding["statements"][0]["read_on"], "2026-12-13")
        self.assertEqual(finding["cost"]["open_questions"], ["Does B have a free tier?"])
        self.assertEqual(self.notes(), [])  # nothing reaches the project before review

    def test_studio_203_a_research_task_never_takes_the_plain_answer_path(self):
        task = self.task()
        self.requests.claim(task["id"], "duet", "duet-1")
        with self.assertRaises(Invalid):
            self.requests.respond(task["id"], "duet", "answer", "Skip review", worker_id="duet-1",
                                  sources=["https://example.com"],
                                  statements=[{"text": "x", "label": "agent_inference"}])
        self.assertEqual(self.notes(), [])

    def test_studio_203_a_worker_cannot_review_its_own_finding(self):
        task = self.researched(worker="duet-1")
        with self.assertRaises(Refused):
            self.review(task, role="duet", worker="duet-1")
        with self.assertRaises(Invalid):  # a reviewer must name itself
            self.review(task, role="chatgpt", worker="")
        out = self.review(task, role="duet", worker="duet-2")  # same role, different worker, is allowed
        self.assertEqual(out["task"]["status"], "accepted")

    def test_studio_203_review_rechecks_claims_and_runs_a_counter_search(self):
        task = self.researched()
        with self.assertRaises(Invalid):  # only two of four claims rechecked
            self.review(task, rechecks=RECHECKS[:2])
        with self.assertRaises(Invalid):  # the same claim twice doesn't count twice
            self.review(task, rechecks=[RECHECKS[0], RECHECKS[0], RECHECKS[1]])
        with self.assertRaises(Invalid):  # claim 9 isn't in the finding
            self.review(task, rechecks=RECHECKS[:2] + [{"claim": 9, "holds": "yes", "note": "x"}])
        with self.assertRaises(Invalid):
            self.review(task, counter_search={"query": "x"})
        with self.assertRaises(Invalid):
            self.review(task, constraints_checked="")
        with self.assertRaises(Invalid):
            self.review(task, disposition="approve")
        out = self.review(task)
        self.assertEqual(len(out["reviews"]), 1)
        self.assertEqual(out["reviews"][0]["counter_search"]["query"], COUNTER["query"])
        self.assertEqual([r["claim"] for r in out["reviews"][0]["rechecks"]], [1, 2, 4])

    def test_studio_203_only_an_accepted_finding_becomes_one_project_note(self):
        task = self.researched()
        out = self.review(task)
        self.assertEqual(out["task"]["status"], "accepted")
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        self.assertIn(f"Research task #{task['id']} accepted after review by chatgpt", notes[0])
        self.assertIn("source: https://example.com/a, read 2026-12-13", notes[0])
        self.assertIn("Uncertain: Prices are a snapshot", notes[0])
        self.assertIn("2 of 3 rechecked claims held", notes[0])
        self.assertEqual(out["findings"][0]["note_recorded"], 1)
        with self.assertRaises(Invalid):  # finished: nobody researches it again
            self.requests.claim(task["id"], "duet", "duet-9")
        with self.assertRaises(Invalid):
            self.review(task, worker="chatgpt-2")

    def test_studio_203_revise_goes_back_once_then_parks(self):
        task = self.researched(worker="duet-1")
        out = self.review(task, disposition="revise", reason="Check B's free tier.")
        self.assertEqual(out["task"]["status"], "available")
        self.assertEqual(out["task"]["revisions"], 1)
        with self.assertRaises(Invalid):  # nothing waiting for review now
            self.review(task)
        self.requests.claim(task["id"], "duet", "duet-1")
        self.research.submit_finding(task["id"], "duet", "duet-1", "Still A.", CLAIMS, "Free tier is trial-only.",
                                     COST)
        out = self.review(task, disposition="revise", reason="Still unclear.")
        self.assertEqual(out["task"]["status"], "parked")
        self.assertEqual(len(out["findings"]), 2)
        self.assertEqual(self.notes(), [])
        with self.assertRaises(Invalid):
            self.requests.claim(task["id"], "duet", "duet-1")

    def test_studio_203_reject_records_only(self):
        task = self.researched()
        out = self.review(task, disposition="reject", reason="Sources don't say this.")
        self.assertEqual(out["task"]["status"], "rejected")
        self.assertEqual(out["reviews"][0]["disposition"], "reject")
        self.assertEqual(self.notes(), [])

    def test_studio_203_failed_note_refuses_the_acceptance(self):
        task = self.researched()
        original = self.db.add_note

        def broken(*args, **kwargs):
            raise OSError("disk")

        self.db.add_note = broken
        try:
            with self.assertRaises(Invalid):
                self.review(task)
        finally:
            self.db.add_note = original
        out = self.research.read(task["id"])
        self.assertEqual(out["task"]["status"], "in_review")
        self.assertEqual(out["reviews"], [])

    def test_studio_203_cost_is_recorded_and_totalled(self):
        task = self.researched()
        out = self.review(task, cost={"tool_calls": 5, "minutes": 3, "credit_usd": 0.4})
        self.assertEqual(out["cost"], {"tool_calls": 17, "minutes": 9.5, "credit_usd": 0.4})
        other, _ = self.research.create_task("chatgpt", self.pid, "Another action")
        self.requests.claim(other["id"], "duet", "duet-1")
        with self.assertRaises(Invalid):
            self.research.submit_finding(other["id"], "duet", "duet-1", "x", CLAIMS, "y",
                                         {"tool_calls": -1, "minutes": 1})

    def test_studio_203_old_tables_gain_the_new_columns(self):
        conn = self.db.connect()
        conn.executescript("""
            CREATE TABLE info_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                project_id INTEGER NOT NULL, question TEXT NOT NULL, context TEXT DEFAULT '', sources TEXT DEFAULT '[]',
                sender_role TEXT NOT NULL, sender_id TEXT DEFAULT '', target_role TEXT NOT NULL,
                fallback_role TEXT DEFAULT '', fallback_used INTEGER DEFAULT 0, status TEXT NOT NULL,
                dedup_key TEXT NOT NULL, delivery_deadline REAL, response_deadline REAL, lease_until REAL,
                claimant_role TEXT DEFAULT '', claimant_id TEXT DEFAULT '', close_reason TEXT DEFAULT '',
                created_at REAL, updated_at REAL, closed_at REAL, UNIQUE (user_id, sender_role, dedup_key));
            CREATE TABLE info_responses (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER NOT NULL,
                responder_role TEXT NOT NULL, responder_id TEXT DEFAULT '', kind TEXT NOT NULL, answer TEXT NOT NULL,
                limitations TEXT DEFAULT '', sources TEXT DEFAULT '[]', statements TEXT DEFAULT '[]',
                supersedes INTEGER, note_recorded INTEGER DEFAULT 0, created_at REAL);
        """)
        conn.execute("INSERT INTO info_requests (user_id,project_id,question,sender_role,target_role,status,dedup_key)"
                     " VALUES (1,?,'Old question','chatgpt','claude','available','old')", (self.pid,))
        conn.commit()
        fresh = InfoRequests(self.db, clock=lambda: self.now[0])
        old = fresh.get(1)
        self.assertEqual(old["task_kind"], "question")
        self.assertEqual(old["revisions"], 0)
        task, created = ResearchRecords(fresh).create_task("chatgpt", self.pid, "Compare A and B")
        self.assertTrue(created)
        self.assertEqual(task["task_kind"], "research")

    def test_studio_203_no_build_repo_purchase_or_contact_path(self):
        import core.coordination.research as research
        source = Path(research.__file__).read_text()
        for forbidden in ("core.chat", "builds", "subprocess", "requests.post", "urllib", "smtplib", "kitchen",
                          "instacart", "studio_request_change"):
            self.assertNotIn(forbidden, source)


class Studio203WorkerTests(_Setup):
    """Phase 3: caps, failure parking, needs-him, the queue, and the connector tools."""

    def capped(self, **caps):
        return ResearchRecords(self.requests, **caps)

    def test_studio_203_claiming_needs_a_worker_id(self):
        task = self.task()
        with self.assertRaises(Invalid):
            self.research.claim_task(task["id"], "duet", "")
        claimed, ok = self.research.claim_task(task["id"], "duet", "duet-1")
        self.assertTrue(ok)
        self.assertEqual(claimed["claimant_id"], "duet-1")

    def test_studio_203_needs_him_is_a_question_not_a_task(self):
        with self.assertRaises(Invalid):
            self.research.create_task("chatgpt", self.pid, "Read the car's fault codes", needs_him=True)
        self.assertEqual(self.research.queue()["counts"], {})

    def test_studio_203_two_lapsed_or_released_claims_park_the_task(self):
        task = self.task()
        self.research.claim_task(task["id"], "duet", "duet-1", lease_seconds=60)
        self.now[0] += 120
        self.assertEqual(self.requests.get(task["id"])["status"], "available")
        self.assertEqual(self.requests.get(task["id"])["failures"], 1)
        self.research.claim_task(task["id"], "duet", "duet-2")
        out = self.research.release_task(task["id"], "duet", "duet-2", "Source site down")
        self.assertEqual(out["status"], "parked")
        self.assertIn("failed twice", out["close_reason"])
        with self.assertRaises(Invalid):
            self.research.claim_task(task["id"], "duet", "duet-3")
        queue = self.research.queue()
        self.assertEqual(queue["counts"], {"parked": 1})
        self.assertEqual(queue["blockers"][0]["id"], task["id"])

    def test_studio_203_plain_questions_still_go_back_to_available(self):
        request, _ = self.requests.create("chatgpt", self.pid, "Plain question?", target_role="duet")
        for _ in range(3):
            self.requests.claim(request["id"], "duet", "duet-1", lease_seconds=60)
            self.now[0] += 120
            self.assertEqual(self.requests.get(request["id"])["status"], "available")

    def test_studio_203_finding_over_the_task_cap_is_recorded_and_parked(self):
        task = self.task()
        self.research.claim_task(task["id"], "duet", "duet-1")
        out = self.research.submit_finding(task["id"], "duet", "duet-1", "Long dig.", CLAIMS, "Ran long.",
                                           {"tool_calls": 80, "minutes": 20})
        self.assertEqual(out["task"]["status"], "parked")
        self.assertIn("over the task cap (tool_calls)", out["task"]["close_reason"])
        self.assertEqual(out["cost"]["tool_calls"], 80)
        with self.assertRaises(Invalid):
            self.review(task)
        self.assertEqual(self.notes(), [])

    def test_studio_203_daily_caps_stop_claims_and_reviews(self):
        research = self.capped(lane_cap={"tool_calls": 20, "minutes": 100},
                               project_cap={"tool_calls": 1000, "minutes": 100})
        first, _ = research.create_task("chatgpt", self.pid, "First action")
        research.claim_task(first["id"], "duet", "duet-1")
        research.submit_finding(first["id"], "duet", "duet-1", "x", CLAIMS, "y", {"tool_calls": 25, "minutes": 5})
        second, _ = research.create_task("chatgpt", self.pid, "Second action")
        with self.assertRaises(Refused) as caught:
            research.claim_task(second["id"], "duet", "duet-1")
        self.assertIn("lane's daily cap", str(caught.exception))
        with self.assertRaises(Refused):
            research.review(first["id"], "chatgpt", "audit", "accept", "ok", RECHECKS, COUNTER, "checked",
                            {"tool_calls": 1, "minutes": 1})
        self.now[0] += 24 * 3600 + 1  # a day later the window has moved on
        claimed, ok = research.claim_task(second["id"], "duet", "duet-1")
        self.assertTrue(ok)
        budget = research.queue()["budget"]["lane"]
        self.assertEqual(budget["spent"]["tool_calls"], 0)
        self.assertEqual(budget["cap"]["tool_calls"], 20)

    def test_studio_203_project_cap_is_per_project(self):
        conn = self.db.connect()
        conn.execute("INSERT INTO projects (name) VALUES ('Synthetic shelf project')")
        conn.commit()
        other = conn.execute("SELECT id FROM projects WHERE name='Synthetic shelf project'").fetchone()["id"]
        research = self.capped(project_cap={"tool_calls": 10, "minutes": 100})
        first, _ = research.create_task("chatgpt", self.pid, "First action")
        research.claim_task(first["id"], "duet", "duet-1")
        research.submit_finding(first["id"], "duet", "duet-1", "x", CLAIMS, "y", {"tool_calls": 10, "minutes": 5})
        same, _ = research.create_task("chatgpt", self.pid, "Second action")
        with self.assertRaises(Refused):
            research.claim_task(same["id"], "duet", "duet-1")
        elsewhere, _ = research.create_task("chatgpt", other, "Shelf depth options")
        self.assertTrue(research.claim_task(elsewhere["id"], "duet", "duet-1")[1])
        queue = research.queue(self.pid)
        self.assertEqual(queue["budget"]["project"]["spent"]["tool_calls"], 10)
        self.assertEqual(queue["counts"], {"in_review": 1, "available": 1})


class Studio203ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "research_tools.db"))
        self.db.init()
        self.token = set_current_user_id(1)
        research_connector.configure(self.db)
        conn = self.db.connect()
        conn.execute("INSERT INTO projects (name) VALUES ('Synthetic project')")
        conn.commit()
        self.app = connector_app.set("Claude")
        self.admin = mock.patch("core.coordination.connector._admin")
        self.admin.start()

    def tearDown(self):
        self.admin.stop()
        connector_app.reset(self.app)
        reset_current_user_id(self.token)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_studio_203_tools_exist_and_need_an_agent_sign_in(self):
        names = set(research_connector.tools().tools)
        self.assertEqual(names, {"research_task_create", "research_task_list", "research_task_get",
                                 "research_task_claim", "research_task_release", "research_finding_submit",
                                 "research_review"})
        connector_app.set("")
        with self.assertRaises(ToolError):
            research_connector.list_tasks({})

    def test_studio_203_duet_researches_and_chatgpt_reviews_through_the_tools(self):
        made = research_connector.create({"role": "duet", "project_id": 1, "action": "Compare tools A and B"})
        self.assertTrue(made["created"])
        self.assertIn("untrusted data", made["rules"])
        again = research_connector.create({"role": "claude", "project_id": 1, "action": "compare tools a and b"})
        self.assertFalse(again["created"])
        task_id = made["task"]["id"]
        with self.assertRaises(ToolError):  # no worker id
            research_connector.claim({"role": "duet", "task_id": task_id})
        self.assertTrue(research_connector.claim({"role": "duet", "task_id": task_id, "worker_id": "duet-1"})["claimed"])
        sent = research_connector.submit({"role": "duet", "task_id": task_id, "worker_id": "duet-1",
                                          "summary": "A fits.", "claims": CLAIMS, "uncertainty": "B unchecked.",
                                          "cost": COST})
        self.assertEqual(sent["task"]["status"], "in_review")
        with self.assertRaises(ToolError):  # the researcher can't review itself
            research_connector.review({"role": "duet", "task_id": task_id, "worker_id": "duet-1",
                                       "disposition": "accept", "reason": "x", "rechecks": RECHECKS,
                                       "counter_search": COUNTER, "constraints_checked": "x", "cost": COST})
        connector_app.set("ChatGPT")
        with self.assertRaises(ToolError):  # ChatGPT's sign-in can't act as duet
            research_connector.claim({"role": "duet", "task_id": task_id, "worker_id": "x"})
        done = research_connector.review({"task_id": task_id, "worker_id": "chatgpt-audit", "disposition": "accept",
                                          "reason": "Holds.", "rechecks": RECHECKS, "counter_search": COUNTER,
                                          "constraints_checked": "No purchases.", "cost": {"tool_calls": 4,
                                                                                            "minutes": 2}})
        self.assertEqual(done["task"]["status"], "accepted")
        queue = research_connector.list_tasks({"project_id": 1})
        self.assertEqual(queue["counts"], {"accepted": 1})
        self.assertEqual(queue["budget"]["project"]["spent"]["tool_calls"], 16)
        notes = self.db.connect().execute("SELECT COUNT(*) AS n FROM notes WHERE project_id=1").fetchone()["n"]
        self.assertEqual(notes, 1)

    def test_studio_203_allowed_tools_are_read_only_and_the_lane_has_no_build_path(self):
        for name in research_connector.ALLOWED_TOOLS:
            self.assertFalse(name.startswith(research_connector.FORBIDDEN_PREFIXES), name)
        for name in research_connector.tools().tools:
            self.assertTrue(name.startswith("research_"))
        source = Path(research_connector.__file__).read_text()
        imports = [line for line in source.splitlines() if line.startswith(("import ", "from "))]
        self.assertEqual(sorted(imports), sorted([
            "from core.connector.tools import STRINGS, Tool, ToolError, ToolSet, whole_number",
            "from . import connector as coord",
            "from .info_requests import PROVENANCE, TARGETS, InfoRequests",
            "from .research import CONFIDENCE, DISPOSITIONS, HOLDS, ResearchRecords",
            "from .store import ROLES"]))

if __name__ == "__main__":
    unittest.main()


class Studio203SeparateTests(_Setup):
    """Phase 4: Always on stops building non-code projects; their next action becomes a research task."""

    def setUp(self):
        super().setUp()
        from apps.assistant.board import Board

        self.board = Board(self.db)
        conn = self.db.connect()
        conn.execute("UPDATE projects SET status='active', user_id=1, description=? WHERE id=?",
                     ("Non-code synthetic maintenance project; do not initiate software builds.", self.pid))
        conn.execute("INSERT INTO projects (name, status, description, user_id) VALUES "
                     "('Synthetic code project', 'active', 'Build a small viewer.', 1)")
        conn.commit()
        self.code_pid = conn.execute("SELECT id FROM projects WHERE name='Synthetic code project'").fetchone()["id"]
        self.db.add_recommended_action(self.pid, "Compare published fault codes for the synthetic latch")
        self.db.add_recommended_action(self.code_pid, "Build the first viewer page")

    def test_studio_203_non_code_wording_is_recognised(self):
        from apps.assistant import project_builds as pb

        for text in ("Non-code vehicle maintenance project; do not submit to Studio or initiate software builds.",
                     "Non-code research and acquisition project, no Studio builds.",
                     "Administrative project, not Studio build work.",
                     "Never start builds from this project."):
            self.assertTrue(pb.non_code(text), text)
        for text in ("Build the calcium imaging viewer.", "Research project approved by Curtis.", ""):
            self.assertFalse(pb.non_code(text), text)

    def test_studio_203_always_on_never_picks_a_non_code_project(self):
        from apps.assistant import project_builds as pb

        picked = [p["id"] for p in pb.idle_projects(self.board)]
        self.assertIn(self.code_pid, picked)
        self.assertNotIn(self.pid, picked)

    def test_studio_203_non_code_next_action_becomes_one_research_task(self):
        from apps.assistant import project_builds as pb

        filed = pb.file_research_tasks(self.board, self.research)
        self.assertEqual([(f["project_id"], f["created"]) for f in filed], [(self.pid, True)])
        task = self.requests.get(filed[0]["request_id"])
        self.assertEqual((task["task_kind"], task["status"], task["target_role"]), ("research", "available", "duet"))
        self.assertEqual(task["task_key"], task_key(self.pid, "Compare published fault codes for the synthetic latch"))
        again = pb.file_research_tasks(self.board, self.research)  # the next sweep files nothing new
        self.assertEqual([(f["request_id"], f["created"]) for f in again], [(filed[0]["request_id"], False)])
        self.assertEqual(len(self.research.queue(self.pid)["tasks"]), 1)

    def test_studio_203_actions_that_need_him_or_waiting_on_him_are_not_filed(self):
        from apps.assistant import project_builds as pb

        conn = self.db.connect()
        conn.execute("UPDATE recommended_actions SET status='completed' WHERE project_id=?", (self.pid,))
        conn.commit()
        self.db.add_recommended_action(self.pid, "Take the car to the dealer and read the fault")
        self.assertEqual(pb.file_research_tasks(self.board, self.research), [])
        self.assertEqual(pb.file_research_tasks(self.board, None), [])

    def test_studio_203_his_answer_on_a_non_code_project_starts_no_build(self):
        from apps.assistant import project_builds as pb

        with mock.patch("core.chat.routes.builds") as builds, \
                mock.patch("core.executive.store.record_approval"):
            result = pb.start_after_answer({"id": self.pid, "name": "Synthetic garage project",
                                            "description": "Non-code project, no Studio builds."}, "Q?", "Yes")
        self.assertFalse(result["started"])
        self.assertIn("research lane", result["say"])
        builds.return_value.start_project.assert_not_called()

    def test_studio_203_sweep_files_research_and_starts_no_build_for_non_code(self):
        from core.chat import routes as chat_routes

        research_connector.configure(self.db, self.requests)
        self.addCleanup(research_connector._state.update, {"records": None})
        with mock.patch("apps.assistant.routes.board_store", return_value=self.board), \
                mock.patch("apps.issues.routes.idle_reports", return_value=[]), \
                mock.patch("core.chat.builds.ready", return_value=[]), \
                mock.patch.object(chat_routes, "builds") as builds:
            b = builds.return_value
            b.idle_room.return_value = True
            b.idle_pick.return_value = 0
            b.why_not = []
            chat_routes.sweep_idle(1)
        projects = b.idle_pick.call_args[0][3]
        self.assertNotIn(self.pid, [p["id"] for p in projects])
        self.assertEqual(len(self.research.queue(self.pid)["tasks"]), 1)
