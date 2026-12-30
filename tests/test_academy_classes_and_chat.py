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
                    "rubric": {"model_answer": "SECRET MODEL ANSWER", "criteria": ["Blocks private IPs"]},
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
        self.tmp.cleanup()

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

        # Cross-user filing on another user's campaign is rejected
        other_tok = set_current_user_id(self.other_uid)
        try:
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
