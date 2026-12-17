"""Studio #236 phase 0, part 2: an invited Kitchen cook tries Ask Dieter, the Chat page and Memory.

Made-up accounts only. The owner has memory notes (a standard and a private one), a Chat page conversation, an Ask
Dieter exchange and an older chat message, all carrying a marker word. A second person, invited into Kitchen only
and past Kitchen's privacy and terms step, then opens every chat and memory page, sends every chat and memory form
with the owner's note and conversation numbers, and calls the memory connector tools. Nothing the owner wrote may
show up in any answer, and the owner's notes and conversations must be exactly as they were afterwards. Ask Dieter's
answer is stood in for by one that repeats the memory notes it would be given, so a leak through the chat's
context shows up here without a model. Findings: docs/kitchen_beta_isolation_review.md.
"""

import os
import secrets
import tempfile
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

SECRET = "zqx-owner-tarragon"

# Every place the owner's chat and memory are kept, and the column that says whose row it is.
OWNER_TABLES = (("dieter_memory", "user_id"), ("dieter_chats", "user_id"), ("dieter_chat_messages", "user_id"),
                ("dieter_conversations", "user_id"), ("chat_messages", "user_id"))


class Studio236AskDieterMemoryProbe(unittest.TestCase):
    def setUp(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api

        from apps.kitchen.onboarding import Consent
        from core import conversations
        from core.chat import routes as chat_routes
        from core.chat.store import ChatStore
        from core.memory import connector as memory_connector, crypto
        from core.memory.store import MemoryStore
        from core.invitations import Invitations
        from database import Database

        key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        key.start()
        self.addCleanup(key.stop)

        from apps.kitchen.shopping import router as shopping

        self.api = api
        self.memory = memory_connector
        self.shopping = shopping
        self.old_db = api.db
        self.old_memory = dict(memory_connector._state)
        self.old_shopping = dict(shopping._state)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio236_chat.db"))
        self.db.init()
        api.db = self.db
        memory_connector.configure(self.db)
        # Pages a Kitchen-only account can't open send it to the Kitchen home, which reads the shopping lists.
        shopping.configure(self.db, meal_sources=api.shopping_meal_sources,
                           pending_meals=api.shopping_pending_meals,
                           component_sources=api.shopping_component_sources)
        shopping._state["thanksgiving"] = lambda: (None, [])

        # Whoever is signed in, the chat's answer repeats the memory notes it would be handed, so a leak through
        # the chat's context shows in the answer. No model is called.
        def chat_answer(text, history, page_url, unlock, extra=None):
            return {"reply": f"You said {text}. Notes: {memory_connector.context()}", "do": []}

        def ask_dieter(message):
            with memory_connector.access("chat", message.memory_unlock):
                notes = memory_connector.context()
            return {"assistant_message": f"Notes: {notes}", "do": [], "changed_fields": [], "model": "probe"}

        for patch in (mock.patch.dict(chat_routes._setup, {"db": self.db, "answer": chat_answer}),
                      mock.patch.object(api, "dieter_action_route", ask_dieter)):
            patch.start()
            self.addCleanup(patch.stop)

        suffix = uuid.uuid4().hex[:8]
        self.owner = self.db.create_user(f"owner-{suffix}@example.com", "Owner", "x", "admin")
        self.cook = self.db.create_user(f"cook-{suffix}@example.com", "Cook", "x")
        self.cook_email = f"cook-{suffix}@example.com"
        invites = Invitations(self.db)
        made = invites.create("kitchen", self.cook_email, "Cook", self.owner)
        invites.accept(made["token"], self.cook_email, self.cook)
        Consent(self.db).accept(self.cook, True, True)  # past the privacy and terms step, as a real tester would be

        def seed():
            notes = MemoryStore(self.db)
            self.note_id = notes.remember(f"Owner loves {SECRET}", kind="about", source="you")["id"]
            self.private_id = notes.remember(f"Owner hides {SECRET}", kind="about", source="you",
                                             level="private")["id"]
            chats = ChatStore(self.db)
            self.chat_id = chats.create()["id"]
            chats.add(self.chat_id, "user", f"Owner asked about {SECRET}")
            chats.add(self.chat_id, "assistant", f"Owner was told about {SECRET}")
            conversations.add(self.db, user_id=self.owner, said=f"Owner said {SECRET}",
                              reply=f"Dieter answered {SECRET}", answered_by="claude", page_url="/apps/recipes")
            self.db.add_chat_message("user", f"Owner older chat {SECRET}")
        self.as_owner(seed)
        self.before = self.owner_snapshot()

    def tearDown(self):
        self.api.db = self.old_db
        self.memory._state.update(self.old_memory)
        self.shopping._state.update(self.old_shopping)
        if self.db.conn is not None:
            self.db.conn.close()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers

    def owner_snapshot(self):
        """Every row of the owner's notes and conversations, read straight from the tables."""
        conn = self.db.connect()
        try:
            return {table: sorted(tuple(row) for row in conn.execute(
                f"SELECT * FROM {table} WHERE {column} = ?", (self.owner,)).fetchall())
                for table, column in OWNER_TABLES}
        finally:
            self.db.close()

    def as_user(self, user_id, fn):
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(user_id)
        try:
            return fn()
        finally:
            reset_current_user_id(token)

    def as_owner(self, fn):
        return self.as_user(self.owner, fn)

    def client_for(self, user_id):
        # The owner's pages must work outright; the cook's may refuse, but never with a server error.
        client = TestClient(self.api.app, raise_server_exceptions=user_id == self.owner)
        token = secrets.token_urlsafe(16)
        self.db.create_session(user_id, self.api.hash_session_token(token),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, token)
        return client

    def assert_no_leak(self, label, text):
        self.assertNotIn(SECRET, text or "", f"{label} showed the owner's chat or memory to the invited cook")

    def assert_owner_unchanged(self, label):
        self.assertEqual(self.before, self.owner_snapshot(), f"{label} changed the owner's chat or memory")

    # ------------------------------------------------------------------ the probe can see a leak

    def test_studio_236_control_owner_sees_their_own_chat_and_memory(self):
        """If the owner can't see the marker either, the checks below would pass for the wrong reason."""
        for table, _ in OWNER_TABLES:
            with self.subTest(table=table):
                self.assertIn(SECRET, repr(self.before[table]), table)
        client = self.client_for(self.owner)
        for url in ("/memory", f"/chat/{self.chat_id}"):
            with self.subTest(url=url):
                answer = client.get(url)
                self.assertEqual(answer.status_code, 200, url)
                self.assertIn(SECRET, answer.text, url)
        asked = client.post("/api/dieter/action", json={"content": "What do you remember?",
                                                        "page_url": "/apps/recipes"})
        self.assertEqual(asked.status_code, 200)
        self.assertIn(SECRET, asked.text, "the stand-in answer must carry the owner's notes for the owner")

        def tools():
            with self.memory.access("assistant"):
                return repr(self.memory.tools().call("memory_search", {"query": "tarragon"}, {"id": self.owner}))
        self.assertIn(SECRET, self.as_owner(tools))

    def test_studio_236_cook_is_signed_in_past_the_kitchen_terms(self):
        """The cook really reaches Kitchen, so a refusal below is the chat or memory saying no, not the sign-in."""
        answer = self.client_for(self.cook).get("/apps/recipes", follow_redirects=True)
        self.assertEqual(answer.status_code, 200)
        self.assertNotIn("/welcome", str(answer.url))

    # ------------------------------------------------------------------ pages and forms

    def test_studio_236_cook_chat_and_memory_pages_show_nothing_of_the_owner(self):
        client = self.client_for(self.cook)
        c = self.chat_id
        pages = ["/chat", f"/chat/{c}", f"/chat/api/{c}/since", "/memory", "/memory/import", "/memory/api/status",
                 "/api/chat/history", "/notifications"]
        for url in pages:
            with self.subTest(url=url):
                answer = client.get(url, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)

    def test_studio_236_cook_ask_dieter_and_chat_change_nothing_of_the_owner(self):
        client = self.client_for(self.cook)
        c = self.chat_id
        sends = [
            ("/api/dieter/action", {"content": "What do you remember about me?", "page_url": "/apps/recipes",
                                    "page_title": "Kitchen"}),
            ("/api/dieter/action", {"content": f"Tell me about {SECRET[:8]}", "page_url": "/apps/recipes/plan"}),
            ("/api/dieter/warm", {}),
            ("/api/chat", {"content": "hello", "include_context": False}),
            ("/chat/api/start", {}),
            (f"/chat/api/{c}/send", {"text": "What did I ask before?", "client_id": "cook-1"}),
        ]
        for url, body in sends:
            with self.subTest(url=url):
                answer = client.post(url, json=body, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)
                self.assert_owner_unchanged(url)
        for url in ("/chat/new", f"/chat/{c}/delete"):
            with self.subTest(url=url):
                answer = client.post(url, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)
                self.assert_owner_unchanged(url)

    def test_studio_236_cook_memory_forms_with_owner_note_ids_change_nothing(self):
        client = self.client_for(self.cook)
        n, p = self.note_id, self.private_id
        forms = [
            ("/memory/add", {"text": "cook likes basil", "kind": "about"}),
            (f"/memory/{n}/keep", {}),
            (f"/memory/{n}/edit", {"text": "cook rewrote this", "kind": "about"}),
            (f"/memory/{p}/edit", {"text": "cook rewrote this", "level": "standard"}),
            (f"/memory/{n}/forget", {}),
            (f"/memory/{p}/forget", {}),
            ("/memory/export", {}),
            ("/memory/import/save", {"export_text": "[]"}),
            ("/memory/api/unlock", {}),
        ]
        for url, data in forms:
            with self.subTest(url=url):
                answer = client.post(url, data=data, follow_redirects=True)
                self.assertLess(answer.status_code, 500, url)
                self.assert_no_leak(url, answer.text)
                self.assert_owner_unchanged(url)
        answer = client.post("/memory/api/lock", json={"token": "anything"})
        self.assertLess(answer.status_code, 500)
        self.assert_owner_unchanged("/memory/api/lock")

    # ------------------------------------------------------------------ the memory Ask Dieter and assistants read

    def test_studio_236_cook_chat_context_holds_none_of_the_owner_notes(self):
        def context(via):
            def read():
                with self.memory.access(via):
                    return self.memory.context()
            return self.as_user(self.cook, read)

        for via in ("chat", "page", "assistant"):
            with self.subTest(via=via):
                self.assert_no_leak(f"memory context ({via})", context(via))

    def test_studio_236_cook_memory_tools_with_owner_note_ids(self):
        from core.connector.tools import ToolError

        tools = self.memory.tools()
        user = {"id": self.cook, "email": self.cook_email}
        calls = [
            ("memory_list", {}),
            ("memory_list", {"kind": "about"}),
            ("memory_search", {"query": "tarragon owner loves hides"}),
            ("memory_search", {"query": SECRET}),
            ("memory_forget", {"note_id": self.note_id}),
            ("memory_forget", {"note_id": self.private_id}),
            ("memory_remember", {"text": "cook likes basil", "assistant": "claude"}),
        ]
        for name, args in calls:
            with self.subTest(tool=name, args=args):
                def call():
                    with self.memory.access("assistant"):
                        try:
                            return repr(tools.call(name, args, user))
                        except ToolError as exc:
                            return str(exc)
                self.assert_no_leak(name, self.as_user(self.cook, call))
                self.assert_owner_unchanged(name)


if __name__ == "__main__":
    unittest.main()
