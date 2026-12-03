"""The Chat page (core/chat, docs/chat_plan.md) through the real app: saved conversations, one person's own,
answered by Dieter's chat with room, safe to resend, private while restricted memories are unlocked."""

import os
import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from core.chat import routes as chat_routes
from core.chat.store import ChatStore
from core.connector import chat
from core.memory import crypto
from database import reset_current_user_id, set_current_user_id
from tests.test_memory_flow import script


class ChatPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db

    def setUp(self):
        key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        key.start()
        self.addCleanup(key.stop)
        self.users = []
        for name in ("Chat Person", "Someone Else"):
            user_id = self.db.create_user(f"chat-{uuid.uuid4().hex[:8]}@example.com", name, "x", "member")
            conn = self.db.connect()
            conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
            conn.commit()
            self.users.append(user_id)
        self.replies = []

        def answer(text, history, page_url, unlock):
            self.replies.append({"text": text, "history": history, "page_url": page_url})
            return {"reply": f"**Sure.** You said: {text}", "do": []}
        patch = mock.patch.dict(chat_routes._setup, {"answer": answer})
        patch.start()
        self.addCleanup(patch.stop)

    def browser(self, who=0):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.users[who], self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def new_chat(self, client):
        made = client.post("/chat/new", follow_redirects=False)
        self.assertEqual(made.status_code, 303)
        return int(made.headers["location"].rsplit("/", 1)[1])

    def test_a_conversation_is_kept_and_carries_on(self):
        me = self.browser(0)
        self.assertIn("No conversations yet", me.get("/chat").text)
        chat_id = self.new_chat(me)
        first = me.post(f"/chat/api/{chat_id}/send", json={"text": "Plan my week of runs", "client_id": "a1"}).json()
        self.assertEqual(first["reply"], "**Sure.** You said: Plan my week of runs")
        me.post(f"/chat/api/{chat_id}/send", json={"text": "Make Tuesday easier", "client_id": "a2"})
        # The model saw the earlier exchange, not this message twice.
        self.assertEqual([h["role"] for h in self.replies[-1]["history"]], ["user", "assistant"])
        self.assertEqual(self.replies[-1]["page_url"], f"/chat/{chat_id}")

        listing = me.get("/chat").text
        self.assertIn("Plan my week of runs", listing)  # titled from the first message
        page = me.get(f"/chat/{chat_id}").text
        self.assertIn("Make Tuesday easier", page)

    def test_resending_a_message_never_answers_it_twice(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        one = me.post(f"/chat/api/{chat_id}/send", json={"text": "hello", "client_id": "same"}).json()
        two = me.post(f"/chat/api/{chat_id}/send", json={"text": "hello", "client_id": "same"}).json()
        self.assertEqual(one, two)
        self.assertEqual(len(self.replies), 1)

        # Saved but not answered (Dieter restarted mid-answer): answered once, not saved again.
        def broken(*args):
            raise RuntimeError("restarting")
        with mock.patch.dict(chat_routes._setup, {"answer": broken}):
            failed = me.post(f"/chat/api/{chat_id}/send", json={"text": "still there?", "client_id": "b"})
        self.assertEqual(failed.status_code, 502)
        again = me.post(f"/chat/api/{chat_id}/send", json={"text": "still there?", "client_id": "b"}).json()
        self.assertIn("still there?", again["reply"])
        token = set_current_user_id(self.users[0])
        try:
            said = [m["text"] for m in ChatStore(self.db).messages(chat_id) if m["role"] == "user"]
        finally:
            reset_current_user_id(token)
        self.assertEqual(said, ["hello", "still there?"])

    def test_only_your_own_conversations(self):
        me, other = self.browser(0), self.browser(1)
        chat_id = self.new_chat(me)
        me.post(f"/chat/api/{chat_id}/send", json={"text": "my secret plan", "client_id": "x"})
        self.assertNotIn("my secret plan", other.get("/chat").text)
        self.assertEqual(other.get(f"/chat/{chat_id}", follow_redirects=False).headers["location"], "/chat")
        self.assertEqual(other.post(f"/chat/api/{chat_id}/send", json={"text": "hi"}).status_code, 404)
        other.post(f"/chat/{chat_id}/delete")
        self.assertIn("my secret plan", me.get(f"/chat/{chat_id}").text)

        me.post(f"/chat/{chat_id}/delete")
        self.assertNotIn("my secret plan", me.get("/chat").text)
        self.assertEqual(me.get(f"/chat/{chat_id}", follow_redirects=False).status_code, 303)

    def test_open_as_a_chat_from_the_sheet(self):
        me = self.browser(0)
        made = me.post("/chat/api/from-sheet", json={"messages": [
            {"role": "me", "text": "what's for dinner"}, {"role": "dieter", "text": "Chili."}, {"card": {}}]}).json()
        page = me.get(made["url"]).text
        self.assertIn("what&#39;s for dinner", me.get("/chat").text)
        self.assertIn("Chili.", page)

    def test_unlocked_messages_are_kept_encrypted(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        with mock.patch.dict(chat_routes._setup, {"private": lambda unlock: unlock == "grant"}):
            me.post(f"/chat/api/{chat_id}/send", json={"text": "about my private thing", "client_id": "p",
                                                       "memory_unlock": "grant"})
        raw = self.db.connect().execute("SELECT text, secret_text FROM dieter_chat_messages WHERE chat_id = ?",
                                        (chat_id,)).fetchall()
        self.assertTrue(all(r["text"] == "" and r["secret_text"] for r in raw))
        self.assertIn("about my private thing", me.get(f"/chat/{chat_id}").text)  # shown to him with the key
        self.assertNotIn("about my private thing", me.get("/chat").text)  # never in the title

    def test_loading_the_store_makes_no_tables(self):
        import tempfile
        from database import Database
        fresh = Database(os.path.join(tempfile.mkdtemp(), "fresh.db"))
        ChatStore(fresh)
        tables = {r[0] for r in fresh.connect().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertNotIn("dieter_chats", tables)


class RoomTests(unittest.TestCase):
    def test_the_chat_page_gets_more_history_and_room(self):
        claude = script("Here's a longer answer.")
        setup = chat.ChatSetup(toolsets=[], page_lists=[])
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(20)]
        chat.answer(setup, "go on", history, "/chat/1", model_call=claude, room=True)
        seen = claude.seen[0]
        self.assertEqual(len(seen["messages"]), 21)
        self.assertIn("Chat page", str(seen["system"]))

        claude = script("Short.")
        chat.answer(setup, "go on", history, "/", model_call=claude)
        self.assertLessEqual(len(claude.seen[0]["messages"]), 9)
        self.assertNotIn("On the Chat page", str(claude.seen[0]["system"]))


if __name__ == "__main__":
    unittest.main()
