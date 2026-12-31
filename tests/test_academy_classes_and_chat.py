import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import api
from apps.academy import classes as academy_classes
from apps.academy import connector as academy_connector
from apps.academy import nav as academy_nav
from apps.academy import routes as academy_routes
from apps.academy.store import AcademyStore
from apps.issues.store import StudioStore
from core import ui
from core.connector.tools import ToolError
from database import Database, reset_current_user_id, set_current_user_id


class AcademyClassesAndChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(db_path=str(Path(self.tmp.name) / "test.db"))
        self.db.init()
        self.store = AcademyStore(self.db)
        self.db.create_user("curtis@example.com", "Curtis", "pw", role="admin")
        self.db.create_user("other@example.com", "Other", "pw")
        self.uid = self.db.get_user_by_email("curtis@example.com")["id"]
        self.other_uid = self.db.get_user_by_email("other@example.com")["id"]
        self.token = set_current_user_id(self.uid)

        self.prev_connector = dict(academy_connector._state)
        academy_connector.configure(self.db, report_filer=api._file_studio_report_from_app)

        self.campaign = self.store.create_campaign(self.uid, "proj-sec", "Security for AI-Coded Systems")
        self.skill = self.store.add_skill(
            self.campaign["id"], "ssrf-guard", "Contain SSRF blast radius",
            "Keep URL fetchers from reaching private services.", [], target=2,
        )
        quest = self.store.propose_quest(
            self.skill["id"],
            {
                "id": "f-ssrf",
                "version": "1",
                "review_status": "accepted",
                "lesson": "Block private destinations and strip unnecessary IAM grants.",
                "challenge": "Write two rules for the preview tool.",
                "simulation": "A preview tool can currently reach private clinic networks and read all charts. Remove one route and one permission.",
                "sources": ["https://owasp.org/"],
                "structured": {
                    "epitome": {"model": "Least privilege bounds mistakes."},
                    "rubric": {"model_answer": "SECRET MODEL ANSWER", "criteria": ["Blocks private IPs", "Limits permissions"]},
                },
            },
            proposer="codex",
        )
        self.store.review_quest(quest["id"], "claude-duet", accepted=True)
        self.evidence_id = self.store.record_learner_evidence(
            self.uid, self.campaign["id"], self.skill["id"], "challenge", "Block 169.254.169.254 and strip IAM.", 1
        )

        app = FastAPI()
        academy_routes.configure(self.db, ui.templates(Path("apps/academy/templates")))
        app.include_router(academy_routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        academy_connector._state.update(self.prev_connector)
        reset_current_user_id(self.token)
        self.db.connect().close()
        self.tmp.cleanup()

    def test_pending_privacy_retry_and_versioned_comparison(self):
        cid, sid = self.campaign["id"], self.skill["id"]
        review = f"/academy/{cid}/review/{self.evidence_id}"
        simulation = self.client.get(f"/academy/{cid}/chapter/{sid}?simulation=1").text
        self.assertIn("Answer the Challenge above for grading", simulation)
        self.assertNotIn("SECRET MODEL ANSWER", simulation)
        args = {"campaign_id": cid, "evidence_id": self.evidence_id}
        for value in (academy_connector.read_campaign(args), academy_connector.read_evidence(args),
                      self.client.get(review).text, self.client.get(f"/academy/{cid}/chapter/{sid}").text):
            self.assertNotIn("SECRET MODEL ANSWER", str(value))
        replacement = self.store.propose_quest(sid, dict(id="next", review_status="accepted",
            lesson="Later lesson", challenge="Changed", simulation="Synthetic"), "author")
        self.store.review_quest(replacement["id"], "second")
        with mock.patch("apps.academy.grader.subscription_turn", return_value=self.grade_result()) as turn:
            page = self.client.post(review + "/grade").text
            self.client.post(review + "/grade")
            turn.assert_called_once()
            self.assertIn("Write two rules", turn.call_args.args[1])
        self.assertIn("SECRET MODEL ANSWER", page)
        self.assertIn("Mastery 2 of 4", page)
        self.assertIn("Good reasoning", page)
        self.assertIn("SECRET MODEL ANSWER", str(academy_connector.read_evidence(args)))
        self.assertEqual(10, self.store.campaign(self.uid, cid)["skills"][0]["xp"])

    @staticmethod
    def grade_result(**changes):
        data = dict(mastery=2, reason="Good reasoning", misconceptions=[], review_on="2027-01-12",
                    rubric_results={"Blocks private IPs": "Met: blocks", "Limits permissions": "Met: limits"})
        return dict(provider="chatgpt", model="test", text=json.dumps({**data, **changes}))

    def test_submit_unlocks_and_outages_remain_pending(self):
        cid, sid = self.campaign["id"], self.skill["id"]
        path = f"/academy/{cid}/chapter/{sid}/evidence"
        second = self.store.add_skill(cid, "next", "Next", "Apply", [self.skill["skill_key"]])
        q = self.store.propose_quest(second["id"], dict(id="b", review_status="accepted",
            lesson="Lesson", challenge="Challenge", simulation="Synthetic"), "author")
        self.store.review_quest(q["id"], "reviewer")
        with mock.patch("apps.academy.grader.subscription_turn") as turn:
            turn.side_effect = [TimeoutError(), None, {"text": "bad"}, self.grade_result(mastery=True),
                                self.grade_result(rubric_results={}), self.grade_result(review_on="bad"),
                                self.grade_result(mastery=1, review_on=""), self.grade_result()]
            for _ in range(6):
                pending = self.client.post(path, data={"answer": "saved"})
                self.assertIn("Grade now", pending.text)
                self.assertNotIn("SECRET MODEL ANSWER", pending.text)
            self.assertIn("Revise", self.client.post(path, data={"answer": "retry"}).text)
            self.assertIn("Continue to next chapter", self.client.post(path, data={"answer": "ok"}).text)
            token = set_current_user_id(self.other_uid)
            try:
                self.assertEqual(404, self.client.post(str(pending.url) + "/grade").status_code)
            finally:
                reset_current_user_id(token)
            self.assertEqual(8, turn.call_count)

    def test_mobile_save_feedback_revision_and_replay(self):
        cid, sid = self.campaign["id"], self.skill["id"]
        chapter = f"/academy/{cid}/chapter/{sid}"
        path = chapter + "/evidence"
        save = {"X-Academy-Submit": "save"}
        grade = {"X-Academy-Submit": "grade"}
        status = {"X-Academy-Submit": "status"}
        original = {"answer": "First <answer>", "after": self.evidence_id, "hints": 1}
        failed = self.grade_result(mastery=1, review_on="", reason="Explain both rules.",
                                   rubric_results={"Blocks private IPs": "Met: blocks",
                                                   "Limits permissions": "Missing: second rule"})
        with mock.patch("apps.academy.grader.subscription_turn",
                        side_effect=[failed, TimeoutError(), self.grade_result()]) as turn:
            saved = self.client.post(path, data=original, headers=save).json()
            review = saved["review"]
            self.assertTrue(saved["grade"])
            self.assertFalse(self.client.get(review, headers=status).json()["graded"])
            self.assertIn("Grade now", self.client.get(review + "?grading=1").text)
            self.assertNotIn("SECRET MODEL ANSWER", self.client.get(chapter).text)
            turn.assert_not_called()
            self.client.post(review + "/grade", headers=grade)
            self.assertTrue(self.client.get(review, headers=status).json()["graded"])
            html = self.client.get(review).text
            self.assertLess(html.index("Mastery 1 of 4"), html.index("Your answer"))
            for page in (html, self.client.get(chapter).text):
                for text in ("Target 2 of 4", "Explain both rules.", "Missing: second rule", "Met: blocks",
                             "Revise &amp; resubmit", "First &lt;answer&gt;</textarea>", "Discuss this feedback"):
                    self.assertIn(text, page)
                self.assertNotIn("Continue to next chapter", page)
            self.assertIn("SECRET MODEL ANSWER", html)
            self.assertNotIn("SECRET MODEL ANSWER", self.client.get(chapter).text)
            self.assertIn('href="' + review + '"', self.client.get(f"/academy/{cid}").text)
            attempt = int(review.split("/")[-1])
            for after in (self.evidence_id, attempt):
                self.assertEqual({"review": review, "grade": False}, self.client.post(
                    path, data={**original, "after": after}, headers=save).json())
            self.assertEqual(409, self.client.post(path, data={**original, "answer": "Stale"}, headers=save).status_code)
            turn.assert_called_once()
            revised = self.client.post(path, data={"after": attempt, "answer": "Both rules", "hints": 1},
                                       headers=save).json()["review"]
            self.assertNotEqual(review, revised)
            self.client.post(revised + "/grade", headers=grade)
            for url in (revised, chapter):
                pending = self.client.get(url).text
                self.assertIn("Grade pending", pending)
                self.assertIn("Grade now", pending)
                self.assertNotIn("Submit evidence", pending)
                self.assertNotIn("SECRET MODEL ANSWER", pending)
            self.assertIn("First &lt;answer&gt;", self.client.get(review).text)
            self.assertIn("See latest attempt", self.client.get(review).text)
            self.assertIn("Passed", self.client.post(revised + "/grade").text)
            self.client.post(revised + "/grade", headers=grade)
            self.assertEqual(3, turn.call_count)
            self.assertIn("Both rules", turn.call_args.args[1])
            self.assertEqual(20, self.store.campaign(self.uid, cid)["skills"][0]["xp"])
            self.assertEqual(3, len(self.store.attempts(self.uid, cid, sid)))
            self.assertEqual([], self.store.attempts(self.other_uid, cid, sid))
            self.assertEqual(404, self.client.get(review.replace(f"/{cid}/", "/999/"), headers=status).status_code)

    def test_record_feedback_validates_attempt_without_changing_progress(self):
        cid = self.campaign["id"]
        args = dict(campaign_id=cid, skill_id=self.skill["id"], evidence_id=self.evidence_id,
                    feedback="Please clarify", category="clarity")
        before = self.store.campaign(self.uid, cid)
        saved = academy_connector.record_feedback(args)
        self.assertEqual([saved], academy_connector.list_feedback(args)["feedback"])
        self.assertIsNone(saved["report_id"])
        self.assertEqual(before, self.store.campaign(self.uid, cid))
        other = self.store.add_skill(cid, "another", "Another", "Learn")
        with self.assertRaises(ToolError):
            academy_connector.record_feedback(dict(args, skill_id=other["id"]))
        token = set_current_user_id(self.other_uid)
        try:
            for fn in (academy_connector.record_feedback, academy_connector.list_feedback):
                with self.assertRaises(ToolError):
                    fn(args)
        finally:
            reset_current_user_id(token)

    def test_classes_catalog_and_routes_render_assignments_and_chat_buttons(self):
        courses = academy_classes.list_classes()
        self.assertGreaterEqual(len(courses), 3)
        self.assertTrue(all(c["assignment_count"] >= 3 for c in courses))

        home = self.client.get("/academy")
        self.assertEqual(200, home.status_code)
        self.assertIn("Classes (assignment mockups)", home.text)
        self.assertIn("/academy/classes/ai-systems-security", home.text)

        cls_page = self.client.get("/academy/classes/ai-systems-security")
        self.assertEqual(200, cls_page.status_code)
        self.assertIn("Securing AI-Coded Web Apps", cls_page.text)
        self.assertIn("data-open-ask", cls_page.text)
        self.assertIn("/academy/classes/ai-systems-security/assignment/ssrf-and-sandbox-boundaries", cls_page.text)

        assign_page = self.client.get(
            "/academy/classes/ai-systems-security/assignment/ssrf-and-sandbox-boundaries?hint=1"
        )
        self.assertEqual(200, assign_page.status_code)
        self.assertIn("Assignment deliverable", assign_page.text)
        self.assertIn("Grading rubric", assign_page.text)
        self.assertIn("Hint 1 of", assign_page.text)
        self.assertIn("Improve this lesson in chat", assign_page.text)

        self.assertEqual(404, self.client.get("/academy/classes/does-not-exist").status_code)
        self.assertEqual(
            404,
            self.client.get("/academy/classes/ai-systems-security/assignment/missing").status_code,
        )

    def test_every_assignment_has_concrete_tappable_checks(self):
        for course in academy_classes.list_classes():
            for assignment in course["assignments"]:
                with self.subTest(assignment=assignment["slug"]):
                    rubric = assignment["rubric"]
                    self.assertTrue(2 <= len(rubric) <= 4)
                    self.assertEqual(len(rubric), len(set(rubric)))
                    self.assertTrue(all(item.strip() for item in rubric))
                    path = f"/academy/classes/{course['slug']}/assignment/{assignment['slug']}"
                    page = self.client.get(path).text
                    self.assertEqual(len(rubric), page.count('role="checkbox" aria-checked="false"'))
                    self.assertIn(f'action="{path}/checkpoint?', page)

    def test_checks_persist_per_learner_and_only_full_rubrics_count(self):
        course = academy_classes.list_classes()[0]
        assignment = course["assignments"][0]
        syllabus = f"/academy/classes/{course['slug']}"
        path = f"{syllabus}/assignment/{assignment['slug']}"
        before = self.store.campaign(self.uid, self.campaign["id"])
        rubric = assignment["rubric"]
        total = course["assignment_count"]

        def save(item, done="1"):
            response = self.client.post(path + "/checkpoint?hint=1", data={"key": item, "done": done},
                                        headers={"Origin": "http://testserver"}, follow_redirects=False)
            self.assertEqual(303, response.status_code)
            self.assertEqual(path + "?hint=1#assignment-checks", response.headers["location"])

        save(rubric[0])
        save(rubric[0])
        self.assertEqual(1, len(AcademyStore(self.db).assignment_checks(self.uid)))
        self.assertIn(f"1 / {len(rubric)} checked", self.client.get(syllabus).text)
        self.assertIn(f"0 / {total} completed", self.client.get(syllabus).text)
        for item in rubric[1:]:
            save(item)
        self.assertEqual(len(rubric), self.client.get(path).text.count('aria-checked="true"'))
        self.assertEqual(1, self.client.get(syllabus).text.count('>Completed</span>'))
        home = self.client.get("/academy").text
        self.assertEqual(1, home.count(f"1 / {total} completed"))
        self.assertIn(f'width: {round(100 / total)}%', home)
        token = set_current_user_id(self.other_uid)
        try:
            self.assertNotIn('aria-checked="true"', self.client.get(path).text)
            self.assertNotIn(f"1 / {total} completed", self.client.get("/academy").text)
            save(rubric[0], "")
        finally:
            reset_current_user_id(token)
        self.assertIn('>Completed</span>', self.client.get(path).text)
        save(rubric[0], "")
        self.assertNotIn('>Completed</span>', self.client.get(syllabus).text)
        self.assertNotIn(f"1 / {total} completed", self.client.get("/academy").text)
        self.assertEqual(before, self.store.campaign(self.uid, self.campaign["id"]))

    def test_invalid_anonymous_and_cross_origin_checks_cannot_write(self):
        course = academy_classes.list_classes()[0]
        assignment = course["assignments"][0]
        path = f"/academy/classes/{course['slug']}/assignment/{assignment['slug']}/checkpoint"
        data = {"key": assignment["rubric"][0], "done": "1"}
        self.assertEqual(400, self.client.post(path, data=dict(data, key="missing")).status_code)
        self.assertEqual(400, self.client.post(path, data=dict(data, done="maybe")).status_code)
        self.assertEqual(404, self.client.post(path.replace(assignment["slug"], "missing"), data=data).status_code)
        self.assertEqual(403, self.client.post(path, data=data, headers={"Origin": "https://other.example"}).status_code)
        token = set_current_user_id(None)
        try:
            self.assertEqual(401, self.client.post(path, data=data).status_code)
        finally:
            reset_current_user_id(token)
        self.assertFalse(self.store.assignment_checks(self.uid))

    def test_dieter_chat_wiring_recognizes_academy_pages_and_restricts_tools(self):
        self.assertIn("/academy", api.DIETER_CHAT_PATHS)
        self.assertIn("/apps/academy", api.DIETER_CHAT_PATHS)
        dock = Path("core/shell/dock.html").read_text(encoding="utf-8")
        self.assertIn('"/academy"', dock)
        self.assertIn("[data-open-ask]", dock)

        where_chapter = api.DIETER_CHAT.where(f"/academy/{self.campaign['id']}/chapter/{self.skill['id']}", "Chapter")
        self.assertIn("academy.chapter", where_chapter)
        self.assertIn(f"campaign_id={self.campaign['id']}", where_chapter)
        self.assertIn(f"skill_id={self.skill['id']}", where_chapter)

        where_assignment = api.DIETER_CHAT.where(
            "/academy/classes/ai-systems-security/assignment/ssrf-and-sandbox-boundaries",
            "Assignment 1",
        )
        self.assertIn("academy.assignment", where_assignment)
        self.assertIn("class_slug=ai-systems-security", where_assignment)
        self.assertIn("assignment_slug=ssrf-and-sandbox-boundaries", where_assignment)

        offered = {s["name"] for s in academy_connector.tools().list() if api.DIETER_CHAT.offer(s)}
        self.assertEqual(academy_connector.CHAT_SAFE_TOOLS, offered)
        for forbidden in (
            "academy_quest_propose",
            "academy_quest_review",
            "academy_evidence_assess",
            "academy_campaign_create",
            "academy_agent_work_record",
        ):
            self.assertNotIn(forbidden, offered)

    def test_lesson_and_evidence_read_strip_answers_and_enforce_ownership(self):
        chapter = academy_connector.read_lesson({"campaign_id": self.campaign["id"], "skill_id": self.skill["id"]})
        self.assertEqual("chapter", chapter["kind"])
        self.assertNotIn("SECRET MODEL ANSWER", str(chapter))

        assignment = academy_connector.read_lesson({
            "class_slug": "neural-signal-ml",
            "assignment_slug": "self-supervised-blind-spot-denoising",
        })
        self.assertEqual("assignment", assignment["kind"])
        self.assertEqual("neural-signal-ml", assignment["class"]["slug"])

        ev = academy_connector.read_evidence({"campaign_id": self.campaign["id"], "evidence_id": self.evidence_id})
        self.assertEqual(self.evidence_id, ev["evidence"]["id"])

        other_tok = set_current_user_id(self.other_uid)
        try:
            with self.assertRaises(ToolError):
                academy_connector.read_lesson({"campaign_id": self.campaign["id"], "skill_id": self.skill["id"]})
            with self.assertRaises(ToolError):
                academy_connector.read_evidence({"campaign_id": self.campaign["id"], "evidence_id": self.evidence_id})
        finally:
            reset_current_user_id(other_tok)

    def test_only_the_latest_linked_feedback_gets_a_confirmation(self):
        cid, sid = self.campaign["id"], self.skill["id"]
        path = f"/academy/{cid}/chapter/{sid}"
        target = dict(target_kind="chapter", campaign_id=cid, skill_id=sid, what="Clarify")
        self.store.record_lesson_feedback(self.uid, **target, summary="Private note")
        self.assertNotIn("Feedback saved in Studio", self.client.get(path).text)
        self.store.record_lesson_feedback(self.uid, **target, summary="First", report_id=11)
        latest = self.store.record_lesson_feedback(self.uid, **target, summary="<b>Next</b>", report_id=12)
        self.store.record_lesson_feedback(self.uid, **target, summary="Another private note")
        page = self.client.get(path).text
        self.assertIn(f'data-last-feedback="{latest["id"]}"', page)
        self.assertIn("&lt;b&gt;Next&lt;/b&gt;", page)
        self.assertIn('href="/apps/issues/12">View Studio #12', page)
        self.assertIn('href="/apps/issues/11">Studio #11', page)
        self.assertEqual(1, page.count("Feedback saved in Studio"))

    def test_report_lesson_improvement_files_executable_studio_report_for_chapter_and_assignment(self):
        # 1) Live chapter feedback -> executable Studio report + visible link on chapter page
        res_chapter = academy_connector.report_lesson_improvement({
            "campaign_id": self.campaign["id"],
            "skill_id": self.skill["id"],
            "evidence_id": self.evidence_id,
            "category": "clarity",
            "summary": "Clarify redirect edge case in challenge prompt",
            "what": "Add an explicit mention of HTTP 302 redirects to private IPs in the challenge prompt and hint 2.",
            "done_when": "Chapter prompt and hint 2 mention redirect re-validation and academy tests pass.",
            "priority": "high",
        })
        self.assertTrue(res_chapter["created"])
        rid = res_chapter["report_id"]
        self.assertIsInstance(rid, int)
        self.assertIn(f"/apps/issues/{rid}", res_chapter["url"])

        report = StudioStore(self.db).report(rid)
        self.assertEqual("Academy", report["area"])
        self.assertIn("## What he wants", report["raw_feedback"])
        self.assertIn("## How he'll know it works", report["raw_feedback"])
        self.assertIn(f"Campaign #{self.campaign['id']}", report["raw_feedback"])
        self.assertIn(f"Skill #{self.skill['id']}", report["raw_feedback"])
        self.assertEqual("high", report["priority"])

        # Mastery and XP must never be modified by lesson chat feedback
        skill_after = self.store.campaign(self.uid, self.campaign["id"])["skills"][0]
        self.assertEqual(0, skill_after["mastery"])
        self.assertEqual(0, skill_after["xp"])

        # Chapter page shows the linked Studio report
        chap_html = self.client.get(f"/academy/{self.campaign['id']}/chapter/{self.skill['id']}").text
        self.assertIn(f"/apps/issues/{rid}", chap_html)
        self.assertIn("Clarify redirect edge case in challenge prompt", chap_html)
        self.assertIn("Discuss or improve this lesson", chap_html)
        self.assertIn("Feedback saved in Studio", chap_html)
        review = self.client.get(f"/academy/{self.campaign['id']}/review/{self.evidence_id}").text
        self.assertIn(f'View Studio #{rid}', review)
        self.assertIn(f'data-last-feedback="{res_chapter["feedback_id"]}"', review)

        # 2) Mocked-up class assignment feedback -> executable Studio report pointing at classes_catalog.json
        res_assign = academy_connector.report_lesson_improvement({
            "class_slug": "ai-systems-security",
            "assignment_slug": "ssrf-and-sandbox-boundaries",
            "category": "rubric",
            "summary": "Add IPv6-mapped IPv4 rubric check",
            "what": "Require checking IPv6-mapped IPv4 addresses like ::ffff:127.0.0.1 in the SSRF assignment rubric.",
        })
        self.assertTrue(res_assign["created"])
        assign_rid = res_assign["report_id"]
        assign_report = StudioStore(self.db).report(assign_rid)
        self.assertEqual("Academy", assign_report["area"])
        self.assertIn("apps/academy/content/classes_catalog.json", assign_report["raw_feedback"])
        self.assertIn("ssrf-and-sandbox-boundaries", assign_report["raw_feedback"])

        assign_html = self.client.get(
            "/academy/classes/ai-systems-security/assignment/ssrf-and-sandbox-boundaries"
        ).text
        self.assertIn(f"/apps/issues/{assign_rid}", assign_html)
        self.assertIn("Add IPv6-mapped IPv4 rubric check", assign_html)
        self.assertIn(f'View Studio #{assign_rid}', assign_html)
        self.assertNotIn(f'href="/apps/issues/{rid}"', assign_html)

        # Cross-user filing on another user's campaign is rejected
        other_tok = set_current_user_id(self.other_uid)
        try:
            other_page = self.client.get("/academy/classes/ai-systems-security/assignment/ssrf-and-sandbox-boundaries")
            self.assertNotIn("Feedback saved in Studio", other_page.text)
            self.assertNotIn(f"/apps/issues/{assign_rid}", other_page.text)
            with self.assertRaises(ToolError):
                academy_connector.report_lesson_improvement({
                    "campaign_id": self.campaign["id"],
                    "skill_id": self.skill["id"],
                    "summary": "Unauthorized edit",
                    "what": "Should fail ownership check.",
                })
        finally:
            reset_current_user_id(other_tok)


if __name__ == "__main__":
    unittest.main()
