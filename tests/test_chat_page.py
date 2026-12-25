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

        def answer(text, history, page_url, unlock, extra=None):
            self.extra = extra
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

    def test_transactional_reply_guidance_is_shared_by_ask_dieter_and_chat(self):
        setup = chat.ChatSetup([], [])
        for room in (False, True):
            prompt = chat._system(setup, room=room)[0]["text"]
            for expected in ("one short sentence", "repeat their",
                             "exactly one concise question", "safety warnings",
                             "explicitly ask for analysis"):
                self.assertIn(expected, prompt)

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
        # One box: on a conversation the dock has a place for the chat's box instead of its own Ask Dieter bar.
        self.assertIn('id="dock-compose"', page)
        self.assertNotIn('id="ask-open"', page)
        self.assertIn('id="ask-open"', me.get("/chat").text)
        page = me.get("/chat").text
        self.assertNotIn('data-app="chat"', page)  # no Chat tab in the dock (Studio #87)
        self.assertNotIn('data-app="music"', page)
        self.assertIn('href="/apps/issues" data-app="issues"', page)  # Studio is in it instead

    def test_streaming_only_follows_when_the_reader_is_near_the_bottom(self):
        page = self.browser(0).get("/ask").text
        self.assertIn("function nearPageBottom()", page)
        self.assertIn("const follow = nearPageBottom();", page)
        self.assertIn('if (follow) waiting.scrollIntoView({block: "end"});', page)
        self.assertIn('if (!matchMedia("(pointer: coarse), (max-width: 899px)").matches) input.focus();', page)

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


    def test_builds_go_to_claude_code_and_its_reply_lands_in_the_conversation(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        me.post(f"/chat/api/{chat_id}/send", json={"text": "my weekly mileage is private-ish", "client_id": "c0"})
        started, ready = [], []
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "build-secret"})
        env.start()
        self.addCleanup(env.stop)
        setup = mock.patch.dict(chat_routes._setup, {"dispatch": started.append,
                                                     "post_ready": lambda *a: ready.append(a)})
        setup.start()
        self.addCleanup(setup.stop)

        sent = me.post(f"/chat/api/{chat_id}/send", json={"text": "Add a dark mode toggle", "client_id": "c1",
                                                          "build": True}).json()
        self.assertTrue(sent["building"])
        self.assertIn("Claude Code", sent["reply"])
        self.assertEqual(len(started), 1)
        build_id = started[0]
        self.assertEqual(len(self.replies), 1)  # the Build button skips Dieter's model

        since = me.get(f"/chat/api/{chat_id}/since?after=0").json()
        self.assertEqual(len(since["running"]), 1)

        # The workflow: needs the build token; reads the request and conversation.
        anyone = TestClient(self.api.app)
        self.assertEqual(anyone.get(f"/chat/api/builds/{build_id}").status_code, 401)
        self.assertEqual(anyone.get(f"/chat/api/builds/{build_id}", headers={"X-Dieter-Build": "nope"}).status_code, 401)
        read = anyone.get(f"/chat/api/builds/{build_id}", headers={"X-Dieter-Build": "build-secret"}).json()
        self.assertEqual(read["request"], "Add a dark mode toggle")
        self.assertIn("Add a dark mode toggle", [m["text"] for m in read["conversation"]])

        usage_url = f"/chat/api/builds/{build_id}/token-usage"
        self.assertEqual(anyone.post(usage_url, json={}).status_code, 401)
        usage = anyone.post(usage_url, headers={"X-Dieter-Build": "build-secret"}, json={
            "provider": "openai", "runner": "codex_local", "session_id": "thread-1",
            "source_kind": "codex_app_server", "input_tokens": 12, "output_tokens": 3})
        self.assertEqual(usage.status_code, 200)
        self.assertTrue(usage.json().get("retired"))

        done = anyone.post(f"/chat/api/builds/{build_id}", headers={"X-Dieter-Build": "build-secret"},
                           json={"status": "replied", "reply": "Done: a toggle in Settings.", "pull_request": 120,
                                 "title": "Dark mode toggle", "tests_passed": True})
        self.assertEqual(done.json()["status"], "replied")
        self.assertEqual(ready[0][1:3], (120, "Dark mode toggle"))
        news = me.get(f"/chat/api/{chat_id}/since?after=0").json()
        self.assertEqual(news["running"], [])
        last = news["messages"][-1]
        self.assertEqual((last["text"], last["do"][0]["type"], last["do"][0]["pull_request"]),
                         ("Done: a toggle in Settings.", "build", 120))
        # Someone else can't see his conversation's news.
        self.assertEqual(self.browser(1).get(f"/chat/api/{chat_id}/since").status_code, 404)

    def test_reporting_a_held_pull_request_creates_its_notification_in_the_same_request(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        started = []
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "build-secret"}), \
                mock.patch.dict(chat_routes._setup, {"dispatch": started.append}), \
                mock.patch("apps.issues.merges.sync_pull", return_value=1) as sync_pull, \
                mock.patch("apps.issues.merges.sync"):
            me.post(f"/chat/api/{chat_id}/send", json={"text": "Fix held notifications", "client_id": "held",
                                                       "build": True})
            response = TestClient(self.api.app).post(
                f"/chat/api/builds/{started[0]}", headers={"X-Dieter-Build": "build-secret"},
                json={"status": "working", "pull_request": 321, "title": "Held notification"})
        self.assertEqual(response.json()["status"], "working")
        sync_pull.assert_called_once()
        self.assertEqual(sync_pull.call_args.args[2], 321)

    def test_a_question_from_a_running_build_is_answered_by_his_next_message(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        started = []
        env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "build-secret"})
        env.start()
        self.addCleanup(env.stop)
        setup = mock.patch.dict(chat_routes._setup, {"dispatch": started.append})
        setup.start()
        self.addCleanup(setup.stop)
        me.post(f"/chat/api/{chat_id}/send", json={"text": "Add a toggle", "client_id": "q1", "build": True})
        build_id = started[0]
        run = TestClient(self.api.app)
        head = {"X-Dieter-Build": "build-secret"}
        run.post(f"/chat/api/builds/{build_id}", headers=head, json={"status": "working"})
        run.post(f"/chat/api/builds/{build_id}", headers=head, json={"progress": "Plan: add it to Settings."})
        self.assertTrue(run.post(f"/chat/api/builds/{build_id}", headers=head,
                                 json={"ask": {"question": "Where?", "options": ["Settings", "Home"]}}).json()["ok"])
        self.assertIsNone(run.get(f"/chat/api/builds/{build_id}/answer", headers=head).json()["answer"])
        self.assertEqual(run.get(f"/chat/api/builds/{build_id}/answer").status_code, 401)
        since = me.get(f"/chat/api/{chat_id}/since?after=0").json()["running"][0]
        self.assertEqual((since["progress"], since["waiting_answer"]), (["Plan: add it to Settings."], True))
        before = len(self.replies)
        me.post(f"/chat/api/{chat_id}/send", json={"text": "Settings", "client_id": "q2"})
        self.assertEqual(len(self.replies), before)  # the model never saw it
        self.assertEqual(run.get(f"/chat/api/builds/{build_id}/answer", headers=head).json()["answer"], "Settings")

    def test_dieters_model_can_hand_over_and_private_chats_stay_in_dieter(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        started = []
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "t"}), \
                mock.patch.dict(chat_routes._setup, {"dispatch": started.append}):
            me.post(f"/chat/api/{chat_id}/send", json={"text": "fix the shopping page", "client_id": "m1"})
            self.assertEqual([t["name"] for t in self.extra["tools"]], ["hand_to_claude_code"])
            token = set_current_user_id(self.users[0])  # as during his request, when the model calls it
            try:
                said = self.extra["call"]["hand_to_claude_code"]({"request": "Fix the shopping page layout"})
            finally:
                reset_current_user_id(token)
            self.assertIn("Claude Code", said)
            self.assertEqual(len(started), 1)
            with mock.patch.dict(chat_routes._setup, {"private": lambda unlock: True}):
                private = me.post(f"/chat/api/{chat_id}/send", json={"text": "build it", "client_id": "m2",
                                                                     "build": True}).json()
            self.assertIn("stays in Dieter", private["reply"])
            self.assertEqual(len(started), 1)

    def test_studio_087_chat_is_not_a_studio_tab(self):
        me = self.browser(0)
        self.assertIn('id="home-form"', me.get("/chat").text)
        url = me.post("/chat/api/start").json()["url"]
        self.assertRegex(url, r"^/chat/\d+$")
        self.assertEqual(me.get(url).status_code, 200)

    def test_a_message_to_claude_goes_to_claude_without_the_model(self):
        for text in ("say hello from Claude Code", "Claude, what do you think of the logo?", "@claude fix it",
                     "ask Claude to make it darker"):
            self.assertTrue(chat_routes.addressed_to_claude(text), text)
        for text in ("what's for dinner", "claude-3 is old", "add milk to the list"):
            self.assertFalse(chat_routes.addressed_to_claude(text), text)
        me = self.browser(0)
        chat_id = self.new_chat(me)
        started = []
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "t"}), \
                mock.patch.dict(chat_routes._setup, {"dispatch": started.append}):
            sent = me.post(f"/chat/api/{chat_id}/send", json={"text": "say hello from Claude Code", "client_id": "h1"}).json()
            self.assertTrue(sent["building"])
            self.assertEqual(len(started), 1)
            self.assertEqual(self.replies, [])
            me.post(f"/chat/api/{chat_id}/send", json={"text": "what's for dinner", "client_id": "h2", "ask_dieter": True})
            self.assertEqual(len(started), 1)
            self.assertEqual(self.replies, [])
            self.assertEqual(chat_routes.builds().take_messages(started[0]), ["what's for dinner"])

    def test_builds_without_settings_say_so(self):
        me = self.browser(0)
        chat_id = self.new_chat(me)
        with mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "", "DIETER_BUILD_TOKEN": ""}):
            sent = me.post(f"/chat/api/{chat_id}/send", json={"text": "build x", "client_id": "n", "build": True})
        self.assertIn("aren't set up yet", sent.json()["reply"])
        with mock.patch.dict(os.environ, {"DIETER_BUILD_TOKEN": ""}):
            self.assertEqual(TestClient(self.api.app).get("/chat/api/builds/1",
                                                          headers={"X-Dieter-Build": ""}).status_code, 401)


class RoomTests(unittest.TestCase):
    def test_the_chat_page_gets_more_history_and_room(self):
        claude = script("Here's a longer answer.")
        setup = chat.ChatSetup(toolsets=[], page_lists=[])
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(20)]
        chat.answer(setup, "go on", history, "/chat/1", model_call=claude, room=True)
        seen = claude.seen[0]
        self.assertEqual(len(seen["messages"]), 21)
        self.assertIn("Chat page", str(seen["system"]))

        claude = script([("extra_tool", {"x": 1})], "Short.")
        calls = []
        chat.answer(setup, "go", [], "/chat/1", model_call=claude, room=True,
                    extra={"tools": [{"name": "extra_tool", "description": "d", "input_schema": {"type": "object"}}],
                           "call": {"extra_tool": calls.append}})
        self.assertEqual(calls, [{"x": 1}])
        self.assertIn("extra_tool", claude.seen[0]["tools"])

        claude = script("Short.")
        chat.answer(setup, "go on", history, "/", model_call=claude)
        self.assertLessEqual(len(claude.seen[0]["messages"]), 9)
        self.assertNotIn("On the Chat page", str(claude.seen[0]["system"]))


if __name__ == "__main__":
    unittest.main()
