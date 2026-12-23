"""Studio #356 Phase 1: bounded Development conversations."""

import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from core.chat import routes as chat_routes


class StudioDevelopmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db

    def setUp(self):
        self.user_id = self.db.create_user(f"development-{uuid.uuid4().hex}@example.com", "owner", "x", "admin")
        self.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (self.user_id,))
        self.db.connect().commit()
        self.calls = []
        provider = ({"id": "fake", "label": "Test subscription", "models": ("fake-1",),
                     "available": True, "reason": ""},)
        self.patches = [mock.patch.object(chat_routes, "ASK_PROVIDERS", provider),
                        mock.patch.object(chat_routes, "_ask_answer", self._answer)]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _answer(self, thread, history, text):
        self.calls.append((thread, history, text))
        return {"text": "Discussion only", "provider": "fake", "model": "fake-1"}

    def browser(self):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.user_id, self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def test_studio_entry_reuses_full_view_and_server_owned_capability(self):
        client = self.browser()
        page = client.get("/apps/issues/development")
        self.assertEqual(200, page.status_code)
        self.assertIn("Development", page.text)
        self.assertEqual(1, page.text.count('id="ask-conversation-form"'))
        made = client.post("/ask/api/threads", json={"source": "development",
                                                      "source_path": "/apps/issues/development"})
        thread = client.get(f"/ask/api/threads/{made.json()['id']}").json()["thread"]
        self.assertEqual("studio.development", thread["capability"])

    def test_development_never_offers_or_accepts_included_credits(self):
        client = self.browser()
        made = client.post("/ask/api/threads", json={"source": "development",
                                                      "source_path": "/apps/issues/development"})
        thread_id = made.json()["id"]
        denied = client.post(f"/ask/api/threads/{thread_id}/route",
                             json={"provider": "included", "model": "gpt-6-luna"})
        self.assertEqual(409, denied.status_code)
        self.assertEqual([], self.calls)

    def test_status_is_local_but_discussion_uses_selected_subscription(self):
        client = self.browser()
        made = client.post("/ask/api/threads", json={"source": "development",
                                                      "source_path": "/apps/issues/development"})
        thread_id = made.json()["id"]
        status = client.post(f"/ask/api/threads/{thread_id}/send", json={"text": "Status?"})
        self.assertEqual(200, status.status_code, status.text)
        self.assertEqual("local", status.json()["metadata"]["route"])
        self.assertEqual([], self.calls)
        chosen = client.post(f"/ask/api/threads/{thread_id}/route",
                             json={"provider": "fake", "model": "fake-1"})
        self.assertEqual(200, chosen.status_code)
        discussed = client.post(f"/ask/api/threads/{thread_id}/send", json={"text": "Help refine this"})
        self.assertEqual(200, discussed.status_code, discussed.text)
        self.assertEqual("studio.development", self.calls[0][0]["capability"])

    def test_forged_report_context_is_rejected_before_thread_creation(self):
        response = self.browser().get("/apps/issues/development?report=999999", follow_redirects=False)
        self.assertEqual(404, response.status_code)

    def test_forged_project_context_is_rejected(self):
        response = self.browser().get("/apps/issues/development?project=999999", follow_redirects=False)
        self.assertEqual(404, response.status_code)

    def test_browser_cannot_relabel_non_studio_context_as_development(self):
        forged = self.browser().post("/ask/api/threads", json={
            "source": "development", "source_path": "/apps/recipes/meals/1"})
        self.assertEqual(403, forged.status_code)
        self.assertEqual([], self.calls)

    def _development_thread(self, client):
        made = client.post("/ask/api/threads", json={"source": "development",
                                                      "source_path": "/apps/issues/development"})
        self.assertEqual(200, made.status_code)
        return made.json()["id"]

    @staticmethod
    def _proposal(**changes):
        value = {"version": 1, "type": "draft_request", "title": "Make the list clearer",
                 "area": "Dieter", "goal": "Show the important item first.",
                 "checks": "The important item appears first.", "constraints": "Keep mobile usable."}
        value.update(changes)
        return value

    def test_preview_is_inert_and_confirmation_is_exactly_once(self):
        client = self.browser()
        thread_id = self._development_thread(client)
        preview = client.post(f"/ask/api/threads/{thread_id}/actions/preview",
                              json={"proposal": self._proposal()})
        self.assertEqual(200, preview.status_code, preview.text)
        self.assertEqual([], self.calls)
        before = self.db.connect().execute("SELECT COUNT(*) FROM app_feedback_reports").fetchone()[0]
        first = client.post(f"/ask/api/threads/{thread_id}/actions/confirm",
                            json={"token": preview.json()["token"]})
        retry = client.post(f"/ask/api/threads/{thread_id}/actions/confirm",
                            json={"token": preview.json()["token"]})
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(200, retry.status_code, retry.text)
        self.assertTrue(first.json()["created"])
        self.assertFalse(retry.json()["created"])
        self.assertEqual(first.json()["report_id"], retry.json()["report_id"])
        after = self.db.connect().execute("SELECT COUNT(*) FROM app_feedback_reports").fetchone()[0]
        self.assertEqual(before + 1, after)
        self.assertEqual([], self.calls)

    def test_unknown_or_malicious_action_shape_is_rejected(self):
        client = self.browser()
        thread_id = self._development_thread(client)
        proposal = self._proposal(type="cancel_build")
        proposal["shell"] = "deploy now"
        response = client.post(f"/ask/api/threads/{thread_id}/actions/preview", json={"proposal": proposal})
        self.assertEqual(400, response.status_code)
        self.assertEqual([], self.calls)

    def test_confirmation_requires_fresh_unchanged_thread(self):
        client = self.browser()
        thread_id = self._development_thread(client)
        preview = client.post(f"/ask/api/threads/{thread_id}/actions/preview",
                              json={"proposal": self._proposal()}).json()
        changed = client.post(f"/ask/api/threads/{thread_id}/route",
                              json={"provider": "fake", "model": "fake-1"})
        self.assertEqual(200, changed.status_code)
        response = client.post(f"/ask/api/threads/{thread_id}/actions/confirm",
                               json={"token": preview["token"]})
        self.assertEqual(409, response.status_code)
        self.assertEqual("stale", response.json()["state"])

    def test_linked_status_and_question_answer_are_local_and_fresh(self):
        client = self.browser()
        thread_id = self._development_thread(client)
        request_preview = client.post(f"/ask/api/threads/{thread_id}/actions/preview",
                                      json={"proposal": self._proposal()}).json()
        report_id = client.post(f"/ask/api/threads/{thread_id}/actions/confirm",
                                json={"token": request_preview["token"]}).json()["report_id"]
        question = self.api.studio_routes.store().ask(
            report_id, "Which version?", ["Small", "Large"], "Small", context="Choose the scope.")

        status = client.get(f"/ask/api/threads/{thread_id}/development-status")
        self.assertEqual(report_id, status.json()["report"]["id"])
        self.assertEqual(question["id"], status.json()["questions"][0]["id"])
        self.assertEqual([], self.calls)

        bad = client.post(f"/ask/api/threads/{thread_id}/actions/preview", json={"proposal": {
            "version": 1, "type": "answer_question", "question_id": question["id"], "answer": "Other"}})
        self.assertEqual(400, bad.status_code)
        preview = client.post(f"/ask/api/threads/{thread_id}/actions/preview", json={"proposal": {
            "version": 1, "type": "answer_question", "question_id": question["id"], "answer": "Small"}})
        self.assertEqual(200, preview.status_code, preview.text)
        answered = client.post(f"/ask/api/threads/{thread_id}/actions/confirm",
                               json={"token": preview.json()["token"]})
        self.assertTrue(answered.json()["answered"])
        stale = client.post(f"/ask/api/threads/{thread_id}/actions/preview", json={"proposal": {
            "version": 1, "type": "answer_question", "question_id": question["id"], "answer": "Small"}})
        self.assertEqual(400, stale.status_code)
        self.assertEqual([], self.calls)

    def test_status_rejects_an_unlinked_or_foreign_question(self):
        client = self.browser()
        thread_id = self._development_thread(client)
        self.assertEqual({"linked": False}, client.get(
            f"/ask/api/threads/{thread_id}/development-status").json())
        response = client.post(f"/ask/api/threads/{thread_id}/actions/preview", json={"proposal": {
            "version": 1, "type": "answer_question", "question_id": 999999, "answer": "Yes"}})
        self.assertEqual(400, response.status_code)
        self.assertEqual([], self.calls)


if __name__ == "__main__":
    unittest.main()
