"""Studio #355 Phase 1: shared Ask Deeter view and bounded, owner-bound threads."""

import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from core.chat import routes
from core.conversation import AllowanceDenied, ThreadStore
from database import reset_current_user_id, set_current_user_id


class AskDeeterConversationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db

    def setUp(self):
        self.users = []
        for label in ("owner", "other"):
            user_id = self.db.create_user(f"ask-{label}-{uuid.uuid4().hex[:8]}@example.com", label, "x", "member")
            self.db.connect().execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
            self.db.connect().commit()
            self.users.append(user_id)
        self.calls = []
        self.provider = ({"id": "fake", "label": "Deterministic test", "models": ("fake-1",),
                          "available": True, "reason": ""},)

        def answer(thread, history, text):
            self.calls.append((dict(thread), list(history), text))
            return {"text": "A **bounded** answer with `code` and [help](https://example.com).",
                    "provider": "fake", "model": "fake-1"}

        providers = mock.patch.object(routes, "ASK_PROVIDERS", self.provider)
        adapter = mock.patch.object(routes, "_ask_answer", answer)
        providers.start(); adapter.start()
        self.addCleanup(providers.stop); self.addCleanup(adapter.stop)

    def browser(self, who=0):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.users[who], self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        client.test_user_id = self.users[who]
        return client

    def new_thread(self, client, source="studio"):
        token = set_current_user_id(client.test_user_id)
        try:
            grant = routes.issue_ask_context_grant(source, "/apps/recipes" if source == "kitchen" else "/apps/trainer")
        finally:
            reset_current_user_id(token)
        made = client.post("/ask/api/threads", json={"context_grant": grant})
        self.assertEqual(200, made.status_code, made.text)
        return made.json()["id"]

    def choose_fake(self, client, thread):
        chosen = client.post(f"/ask/api/threads/{thread}/route", json={"provider": "fake", "model": "fake-1"})
        self.assertEqual(200, chosen.status_code, chosen.text)

    def test_open_list_model_choice_and_status_make_no_provider_request(self):
        client = self.browser()
        page = client.get("/ask?source=studio")
        self.assertEqual(200, page.status_code)
        for text in ("Ask Deeter", "Conversation history", "No provider request is made until you send"):
            self.assertIn(text, page.text)
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        self.assertEqual([], self.calls)
        self.assertEqual(200, client.get(f"/ask/api/threads/{thread}").status_code)
        self.assertEqual([], self.calls)

    def test_send_is_the_only_provider_operation_and_records_actual_route(self):
        client = self.browser()
        thread = self.new_thread(client)
        self.choose_fake(client, thread)
        sent = client.post(f"/ask/api/threads/{thread}/send", json={"text": "Show me code"})
        self.assertEqual(200, sent.status_code, sent.text)
        self.assertEqual("fake-1", sent.json()["metadata"]["model"])
        self.assertEqual(1, len(self.calls))
        saved = client.get(f"/ask/api/threads/{thread}").json()["messages"]
        self.assertEqual(["user", "assistant"], [item["role"] for item in saved])
        page = client.get(f"/ask?thread={thread}").text
        self.assertIn("Show me code", page)
        self.assertIn("fake-1", page)

    def test_threads_are_owner_bound_and_forged_models_fail_closed(self):
        owner, other = self.browser(0), self.browser(1)
        thread = self.new_thread(owner, "kitchen")
        self.assertEqual(404, other.get(f"/ask/api/threads/{thread}").status_code)
        forged = owner.post(f"/ask/api/threads/{thread}/route", json={"provider": "fake", "model": "expensive-id"})
        self.assertEqual(409, forged.status_code)
        self.assertEqual([], self.calls)

    def test_unavailable_provider_fails_before_message_or_adapter(self):
        client = self.browser()
        thread = self.new_thread(client)
        failed = client.post(f"/ask/api/threads/{thread}/send", json={"text": "hello"})
        self.assertEqual(409, failed.status_code)
        self.assertEqual("unavailable", failed.json()["state"])
        self.assertEqual([], self.calls)
        self.assertEqual([], client.get(f"/ask/api/threads/{thread}").json()["messages"])

    def test_history_is_bounded_and_source_capability_is_server_registered(self):
        token = set_current_user_id(self.users[0])
        try:
            store = ThreadStore(self.db)
            thread = store.create("general.ask", "studio", "/apps/issues")
            for index in range(70):
                store.add(thread["id"], "user", f"message {index}")
            self.assertEqual(60, len(store.messages(thread["id"])))
        finally:
            reset_current_user_id(token)
        client = self.browser()
        unknown = self.new_thread(client, "forged-development-label")
        self.assertEqual("general.ask", client.get(f"/ask/api/threads/{unknown}").json()["thread"]["capability"])

    def test_dock_open_no_longer_warms_a_paid_route(self):
        dock = (routes.Path(__file__).parents[1] / "core" / "shell" / "dock.html").read_text(encoding="utf-8")
        self.assertNotIn('fetch("/api/dieter/warm"', dock)
        self.assertIn('location.href = "/ask?grant=', dock)

    def test_included_route_is_visible_only_to_server_eligible_scopes(self):
        class Pilot:
            available = True

            def status(self, user_id):
                return {"remaining_turns": 49, "remaining_units": 49000, "reset_at": 1800000000}

            def answer(self, user_id, thread, history, authorized_context):
                self.authorized_context = authorized_context
                return {"text": "Included answer", "provider": "included", "model": "gpt-6-luna"}

        with mock.patch.object(routes, "_ask_included", Pilot()):
            client = self.browser()
            self.db.connect().execute("UPDATE users SET role='admin' WHERE id=?", (self.users[0],))
            self.db.connect().commit()
            kitchen = self.new_thread(client, "kitchen")
            allowed = client.post(f"/ask/api/threads/{kitchen}/route",
                                  json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(200, allowed.status_code, allowed.text)
            sent = client.post(f"/ask/api/threads/{kitchen}/send", json={"text": "Help with a recipe"})
            self.assertEqual("included_api", sent.json()["metadata"]["route"])
            self.assertIn("Authorized Deeter app: Kitchen", routes._ask_included.authorized_context)
            self.assertIn("Current recipe app page", routes._ask_included.authorized_context)
            studio = self.new_thread(client, "studio")
            forged = client.post(f"/ask/api/threads/{studio}/route",
                                 json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(409, forged.status_code)

            member = self.browser(1)
            member_kitchen = self.new_thread(member, "kitchen")
            denied = member.post(f"/ask/api/threads/{member_kitchen}/route",
                                 json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(409, denied.status_code)

    def test_browser_labels_cannot_mint_an_included_thread(self):
        client = self.browser()
        self.db.connect().execute("UPDATE users SET role='admin' WHERE id=?", (self.users[0],))
        self.db.connect().commit()
        forged = client.post("/ask/api/threads", json={
            "source": "kitchen", "source_path": "/apps/recipes", "context_grant": "forged",
        })
        thread = forged.json()["id"]
        saved = client.get(f"/ask/api/threads/{thread}").json()["thread"]
        self.assertEqual("general.ask", saved["capability"])

    def test_denied_included_task_is_not_saved_to_thread_history(self):
        class Pilot:
            available = True
            def status(self, user_id):
                return {"remaining_turns": 50, "remaining_units": 50000, "reset_at": 1800000000}
            def admit(self, thread, history, text):
                raise AllowanceDenied("Kitchen or Trainer only")

        with mock.patch.object(routes, "_ask_included", Pilot()):
            client = self.browser()
            self.db.connect().execute("UPDATE users SET role='admin' WHERE id=?", (self.users[0],))
            self.db.connect().commit()
            thread = self.new_thread(client, "kitchen")
            chosen = client.post(f"/ask/api/threads/{thread}/route",
                                 json={"provider": "included", "model": "gpt-6-luna"})
            self.assertEqual(200, chosen.status_code)
            denied = client.post(f"/ask/api/threads/{thread}/send", json={"text": "Write software"})
            self.assertEqual(409, denied.status_code)
            self.assertEqual([], client.get(f"/ask/api/threads/{thread}").json()["messages"])

    def test_dock_issues_server_grant_instead_of_browser_source_label(self):
        dock = (routes.Path(__file__).parents[1] / "core" / "shell" / "dock.html").read_text(encoding="utf-8")
        self.assertIn("ask_context_grant(here, page_url)", dock)
        self.assertNotIn("/ask?source={{ here", dock)


if __name__ == "__main__":
    unittest.main()
