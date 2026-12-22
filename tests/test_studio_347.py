"""Studio #347: self-contained decision cards."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.issues import routes
from apps.issues.store import Invalid, StudioStore
from database import Database


class DecisionCardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio.db"))
        self.db.init()
        self.saved = dict(routes._state)
        routes.configure(self.db, require_admin=lambda request: None)
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.report_id = self.db.add_app_feedback_report(
            title="Decision", area="Build system", page_url="/apps/issues", page_title="Studio",
            reporter_name="Curtis", reporter_email="", raw_feedback="Make questions clearer")
        self.store = StudioStore(self.db)

    def tearDown(self):
        routes._state.clear()
        routes._state.update(self.saved)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def test_richer_question_round_trip_and_safe_links(self):
        question = self.store.ask(
            self.report_id, "Approve PR #812?", ["Approve", "Change"], "Approve", "It passed CI.", "claude",
            action_label="Approve after review",
            what_you_need_to_do=["Open the pull request", "Review the change"],
            review_links=[{"label": "Pull request", "url": "https://github.com/example/repo/pull/812"}],
            recommended_why="It is tested.", needs_upload=True)
        self.assertEqual(question["steps"], ["Open the pull request", "Review the change"])
        self.assertTrue(question["needs_upload"])
        self.assertEqual(question["review_links"][0]["label"], "Pull request")
        with self.assertRaises(Invalid):
            self.store.ask(self.report_id, "Unsafe?", review_links=[{"label": "Bad", "url": "javascript:alert(1)"}])
        old = self.store.ask(self.report_id, "Old call still works")
        self.assertEqual(old["steps"], [])

    def test_card_renders_context_links_steps_help_and_upload(self):
        self.db.append_app_feedback_report_action(self.report_id, "note", "Review pull request #812 before deciding.")
        self.store.ask(self.report_id, "Approve PR #812?", context="Check the preview", asked_by="claude",
                       options=["Reviewed", "Defer"], recommended="Reviewed", action_label="I reviewed it",
                       what_you_need_to_do=["On this phone, open the preview", "Return here after checking it"],
                       recommended_why="CI passed", needs_upload=True)
        page = self.client.get("/apps/issues/questions")
        for text in ("Why recommended", "External task — do this outside Deeter", "Recent report context",
                     "These buttons only record your answer. They do not run the external task.",
                     "Explain this / help me do this", "Attach a screenshot or file",
                     "https://github.com/DrEaston/agent_assistant/pull/812"):
            self.assertIn(text, page.text)

    def test_external_task_requires_actionable_context(self):
        with self.assertRaisesRegex(Invalid, "external task needs"):
            self.store.ask(self.report_id, "Sign in?", what_you_need_to_do=["Open PowerShell", "Sign in"])

    def test_upload_media_reference_is_saved_with_answer(self):
        question = self.store.ask(self.report_id, "Show me the screenshot", needs_upload=True)
        media = mock.Mock()
        media.add.return_value = {"id": "med-abc", "page": "/media/med-abc"}
        with mock.patch("core.media.connector.store", return_value=media):
            response = self.client.post(f"/apps/issues/questions/{question['id']}/answer",
                                        data={"text": "Here it is"},
                                        files={"attachment": ("shot.png", b"image", "image/png")},
                                        follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn("Media med-abc", self.store.question(question["id"])["answer"])

    def test_notification_uses_context_and_notes_round_trip_to_3000(self):
        notify = mock.Mock()
        question = self.store.ask(self.report_id, "Choose", context="This explains the actual decision.", asked_by="chatgpt")
        with mock.patch.object(routes, "_notify", return_value=notify):
            routes.post_question(question, user_id=1)
        self.assertEqual(notify.post.call_args.kwargs["body"], "This explains the actual decision.")
        note = "A" * 3000
        self.store.add_note(self.report_id, note)
        self.assertEqual(self.store.report(self.report_id)["history"][-1]["summary"], note)

    def test_question_notification_opens_answer_card_not_reference_destination(self):
        notify = mock.Mock()
        question = self.store.ask(
            self.report_id, "Choose a budget", context="Review the report before deciding.",
            destination_url="/apps/issues/355")
        with mock.patch.object(routes, "_notify", return_value=notify):
            routes.post_question(question, user_id=1)

        posted = notify.post.call_args
        self.assertEqual(posted.kwargs["url"], f"/apps/issues/questions?first={question['id']}")
        page = self.client.get(f"/apps/issues/questions?first={question['id']}")
        self.assertIn('href="/apps/issues/355"', page.text)
        self.assertIn("Choose a budget", page.text)

    def test_completed_deep_link_explains_that_no_action_is_needed(self):
        question = self.store.ask(self.report_id, "Choose a budget", options=["Small", "Large"])
        self.store.answer(question["id"], "Small")
        self.store.ask(self.report_id, "A different open question")

        page = self.client.get(f"/apps/issues/questions?first={question['id']}")
        self.assertIn("No action is needed for this question", page.text)
        self.assertIn("It was answered: Small", page.text)
        self.assertNotIn("Question 1 of", page.text)
        self.assertNotIn("A different open question", page.text)


if __name__ == "__main__":
    unittest.main()
