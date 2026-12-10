"""Dieter's memory through the real app: the Memory page, the connector (ChatGPT and Claude), and Ask Dieter's chat.
Each person only ever sees their own notes."""

import json
import os
import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest import mock

from fastapi.testclient import TestClient

from core.connector import chat, oauth
from core.memory import connector as memory_connector, crypto
from database import reset_current_user_id, set_current_user_id


def script(*turns):
    """A fake Claude: each turn is a list of (tool name, input) calls, or a string reply."""
    turns = list(turns)
    seen = []

    def model_call(system, messages, tools, effort):
        seen.append({"system": system, "messages": list(messages), "tools": [t["name"] for t in tools]})
        turn = turns.pop(0)
        if isinstance(turn, str):
            return NS(stop_reason="end_turn", content=[NS(type="text", text=turn)])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", id=f"t{i}", name=name, input=args)
                                                   for i, (name, args) in enumerate(turn)])
    model_call.seen = seen
    return model_call


class MemoryFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.auth = oauth.OAuth(cls.db, lambda uid: dict(cls.db.get_user_by_id(uid) or {}) or None)

    def setUp(self):
        """Two fresh people for each test: him, and a visiting coach. Dieter's memory key is set."""
        key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        key.start()
        self.addCleanup(key.stop)
        self.users, self.tokens = [], []
        for name in ("Memory Keeper", "Visiting Coach"):
            user_id = self.db.create_user(f"memory-{uuid.uuid4().hex[:8]}@example.com", name, "x", "member")
            conn = self.db.connect()
            conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
            conn.commit()
            self.users.append(user_id)
            self.tokens.append(self.auth.issue("chatgpt-test", user_id, "dieter")["access_token"])

    def browser(self, who=0):
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.users[who], self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def tool(self, tool_name, who=0, **arguments):
        answer = TestClient(self.api.app).post(
            "/mcp", headers={"Authorization": f"Bearer {self.tokens[who]}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": tool_name, "arguments": arguments}}).json()["result"]
        text = answer["content"][0]["text"]
        return {"error": text} if answer["isError"] else json.loads(text)

    def test_page_and_connector_share_one_persons_memory(self):
        mine = self.browser(0)
        empty = mine.get("/memory")
        self.assertEqual(empty.status_code, 200)
        self.assertIn("Nothing yet", empty.text)

        added = mine.post("/memory/add", data={"text": "Doesn't like cilantro", "kind": "about"},
                          follow_redirects=False)
        self.assertEqual(added.status_code, 303)
        saved = self.tool("memory_remember", text="Building the capstone stride detector", kind="ongoing",
                          assistant="chatgpt")
        self.assertEqual(saved["from"], "ChatGPT")
        page = mine.get("/memory").text
        self.assertIn("Doesn&#39;t like cilantro", page)
        self.assertIn("capstone stride detector", page)
        self.assertIn("from ChatGPT", page)
        listed = {n["text"]: n for n in self.tool("memory_list")["notes"]}
        self.assertIn("Doesn't like cilantro", listed)

        # The coach has their own (empty) memory: nothing of his on their page, through the connector or by id.
        coach = self.browser(1)
        self.assertNotIn("cilantro", coach.get("/memory").text)
        self.assertEqual(self.tool("memory_list", who=1)["notes"], [])
        self.assertEqual(self.tool("memory_search", who=1, query="cilantro")["notes"], [])
        note_id = listed["Doesn't like cilantro"]["note_id"]
        self.assertIn("error", self.tool("memory_forget", who=1, note_id=note_id))
        coach.post(f"/memory/{note_id}/forget")
        coach.post(f"/memory/{note_id}/edit", data={"text": "hijacked"})
        self.assertEqual(self.tool("memory_search", query="cilantro")["notes"][0]["text"], "Doesn't like cilantro")

        mine.post(f"/memory/{note_id}/edit", data={"text": "Can't stand cilantro", "kind": "about"})
        self.assertIn("Can&#39;t stand cilantro", mine.get("/memory").text)
        self.tool("memory_forget", note_id=note_id)
        self.assertNotIn("cilantro", mine.get("/memory").text)
        self.assertIn("error", self.tool("memory_remember", text="my password is swordfish"))

    def test_studio_082_external_chat_submits_updates_without_overwriting_memory(self):
        mine = self.browser(0)
        mine.post("/memory/add", data={"text": "Will race the winter 5K", "kind": "ongoing"})
        items = [
            {"text": "Will not race the winter 5K", "speaker": "user", "type": "decision",
             "certainty": "sure", "area": "trainer", "level": "standard"},
            {"text": "Keep training light this week", "speaker": "user", "type": "plan_change",
             "expires": "2026-12-13", "certainty": "sure", "area": "trainer", "level": "standard"},
            {"text": "Consider adding hill strides", "speaker": "assistant", "type": "plan_change",
             "expires": "2026-12-13", "certainty": "sure", "area": "trainer", "level": "standard"},
            {"text": "Which race should be next?", "speaker": "user", "type": "question",
             "certainty": "unsure", "area": "trainer", "level": "standard"},
        ]
        saved = self.tool("chat_update_submit", source="chatgpt", date="2026-12-07",
                          summary="Training choices changed", items=items)
        self.assertEqual(saved["source"], "ChatGPT")
        self.assertEqual([i["status"] for i in saved["items"]],
                         ["conflict", "saved", "suggested", "check"])
        self.assertIsNotNone(saved["items"][0]["conflict_note_id"])
        # The existing confirmed note remains untouched, and a repeated update is retained only as a duplicate.
        self.assertEqual(self.tool("memory_search", query="winter race")["notes"][0]["text"],
                         "Will race the winter 5K")
        again = self.tool("chat_update_submit", source="claude", date="2026-12-07",
                          summary="Same training choice", items=[items[1]])
        self.assertEqual(again["items"][0]["status"], "duplicate")

    def test_external_chat_update_validates_expiry_privacy_and_person(self):
        base = {"text": "Keep this week easy", "speaker": "user", "type": "plan_change",
                "certainty": "sure", "area": "trainer", "level": "standard"}
        bad = self.tool("chat_update_submit", source="chatgpt", date="2026-12-07",
                        summary="Changed the week", items=[base])
        self.assertIn("expires", bad["error"])
        private = dict(base, expires="2026-12-13", text="Private training constraint", level="restricted")
        mine = self.tool("chat_update_submit", source="claude", date="2026-12-07",
                         summary="Private constraint", items=[private])
        self.assertEqual(mine["items"][0]["text"], "(restricted: saved encrypted)")
        other = self.tool("chat_update_submit", who=1, source="claude", date="2026-12-07",
                          summary="Private constraint", items=[private])
        self.assertEqual(other["items"][0]["status"], "saved")

        initialized = TestClient(self.api.app).post(
            "/mcp", headers={"Authorization": f"Bearer {self.tokens[0]}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        ).json()["result"]
        self.assertIn("offer once to update Dieter", initialized["instructions"])
        tools = TestClient(self.api.app).post(
            "/mcp", headers={"Authorization": f"Bearer {self.tokens[0]}"},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        ).json()["result"]["tools"]
        submit = next(t for t in tools if t["name"] == "chat_update_submit")
        self.assertIn("only after they say", submit["description"])

    def test_import_a_chatgpt_export_with_a_preview(self):
        export = json.dumps({"notes": [
            {"id": "x-1", "kind": "about", "text": "Prefers trail runs to the track"},
            {"id": "x-2", "kind": "ongoing", "text": "Learning to bake sourdough", "date": "2025-06", "current": False},
            {"id": "x-3", "kind": "about", "text": "Maybe allergic to cats", "uncertain": True}]}).encode()
        mine = self.browser(0)
        self.assertIn("Choose the export", mine.get("/memory/import").text)
        preview = mine.post("/memory/import", files={"file": ("memories.json", export, "application/json")})
        self.assertEqual(preview.status_code, 200)
        self.assertIn("2 new, 1 to check first", preview.text)
        self.assertEqual(self.tool("memory_list")["notes"], [])  # a preview saves nothing

        form = preview.text.split('name="export_text" value="', 1)[1].split('">', 1)[0]
        import html
        saved = mine.post("/memory/import/save", data={"export_text": html.unescape(form)}, follow_redirects=False)
        self.assertEqual(saved.status_code, 303)
        page = mine.get("/memory").text
        self.assertIn("Check these", page)
        self.assertIn("as of Jun 2025, true then", page)

        # Both assistants find them; the uncertain one stays out until he keeps it.
        found = self.tool("memory_search", query="sourdough")["notes"]
        self.assertEqual((found[0]["as_of"], found[0]["from"]), ("Jun 2025", "ChatGPT (imported)"))
        self.assertIn("true_then", found[0])
        self.assertEqual(self.tool("memory_search", query="cats")["notes"], [])
        self.assertEqual(self.tool("memory_list", who=1)["notes"], [])

        again = mine.post("/memory/import", files={"file": ("memories.json", export, "application/json")})
        self.assertIn("Nothing new to import", again.text)

    def test_ask_dieter_reads_and_saves_notes(self):
        token = set_current_user_id(self.users[0])
        try:
            memory_connector.store().remember("Training for a fast 5K", "ongoing", source="you")
            claude = script([("memory_remember", {"text": "Hates tempo runs", "kind": "about"})],
                            "Got it, no love for tempo runs.")
            out = chat.answer(self.api.DIETER_CHAT, "remember that I hate tempo runs", page_url="/apps/trainer",
                              model_call=claude)
            self.assertEqual(out["reply"], "Got it, no love for tempo runs.")
            first = claude.seen[0]
            self.assertIn("Training for a fast 5K", first["messages"][-1]["content"])
            self.assertIn("memory_remember", first["tools"])
            self.assertIn("Memory:", first["system"][0]["text"])
            notes = {n["text"]: n for n in memory_connector.store().notes()}
            self.assertEqual(notes["Hates tempo runs"]["source_label"], "Ask Dieter")
        finally:
            reset_current_user_id(token)

        token = set_current_user_id(self.users[1])
        try:
            claude = script("Hi!")
            chat.answer(self.api.DIETER_CHAT, "hi", page_url="/apps/trainer", model_call=claude)
            self.assertNotIn("tempo", claude.seen[0]["messages"][-1]["content"])
        finally:
            reset_current_user_id(token)


    def test_export_downloads_notes_and_reads_back_in(self):
        mine = self.browser(0)
        mine.post("/memory/add", data={"text": "Likes oat milk", "kind": "about", "level": "standard"})
        mine.post("/memory/add", data={"text": "Sees a specialist for his knee", "kind": "about",
                                       "level": "restricted"})
        other = self.browser(1)
        other.post("/memory/add", data={"text": "Visitor secret", "kind": "about", "level": "standard"})
        answer = mine.post("/memory/export")
        self.assertIn("attachment", answer.headers["content-disposition"])
        texts = [n["text"] for n in answer.json()["notes"]]
        self.assertEqual(texts, ["Likes oat milk"])  # restricted left out, nobody else's notes
        self.assertNotIn("specialist", answer.text)
        self.assertEqual(mine.post("/memory/export", data={"unlock_token": "wrong"}).json()["notes"].__len__(), 1)
        grant = mine.post("/memory/api/unlock").json()
        full = mine.post("/memory/export", data={"unlock_token": grant["token"]}).json()
        self.assertEqual(sorted(n["text"] for n in full["notes"]),
                         ["Likes oat milk", "Sees a specialist for his knee"])
        from core.memory.store import read_export
        self.assertFalse([r for r in read_export(json.dumps(full)) if r.get("problem")])
        # The other person's grant is no use to this one, and a connector tool can't start an export.
        self.assertEqual(len(other.post("/memory/export", data={"unlock_token": grant["token"]}).json()["notes"]), 1)
        signed_out = TestClient(self.api.app, follow_redirects=False).post("/memory/export")
        self.assertNotIn("notes", signed_out.text[:200] if signed_out.status_code == 200 else "")

    def test_restricted_notes_open_only_with_his_unlock(self):
        mine = self.browser(0)
        mine.post("/memory/add", data={"text": "Sees a specialist for his knee", "kind": "about",
                                       "level": "restricted"})
        mine.post("/memory/add", data={"text": "Sister lives in Denver", "kind": "about", "level": "private"})
        self.assertIn("Sees a specialist", mine.get("/memory").text)  # his page shows it to him
        self.assertEqual(mine.get("/memory/api/status").json()["restricted"], 1)

        # ChatGPT and Claude through the connector: private only by search, restricted never.
        self.assertEqual([n["text"] for n in self.tool("memory_list")["notes"]], [])
        self.assertEqual(self.tool("memory_search", query="denver")["notes"][0]["level"], "private")
        self.assertEqual(self.tool("memory_search", query="specialist knee")["notes"], [])
        # Nor through the general data look-up.
        from core.connector import lookup
        views, _ = lookup.plan_views(self.db.connect(), self.users[0])
        self.assertFalse([t for t in views if t.startswith("dieter_memory")])

        grant = mine.post("/memory/api/unlock").json()
        self.assertEqual(grant["minutes"], 30)
        self.assertEqual(self.tool("memory_search", query="specialist knee")["notes"], [])  # still not the connector
        token = set_current_user_id(self.users[0])
        try:
            with memory_connector.access("chat", grant["token"]) as unlocked:
                self.assertTrue(unlocked)
                self.assertIn("specialist", memory_connector.context())
            with memory_connector.access("chat", "") as unlocked:
                self.assertFalse(unlocked)
                self.assertNotIn("specialist", memory_connector.context())
            with memory_connector.access("assistant", grant["token"]) as unlocked:
                self.assertFalse(unlocked)
        finally:
            reset_current_user_id(token)
        token = set_current_user_id(self.users[1])  # someone else holding his grant gets nothing
        try:
            with memory_connector.access("chat", grant["token"]) as unlocked:
                self.assertFalse(unlocked)
        finally:
            reset_current_user_id(token)

        # While unlocked, Ask Dieter's log keeps neither side of the exchange.
        replies = iter([{"assistant_message": "About your knee...", "model": "claude"},
                        {"assistant_message": "A plain answer.", "model": "claude"}])
        with mock.patch.object(self.api, "dieter_action_route", side_effect=lambda message: next(replies)):
            mine.post("/api/dieter/action", json={"content": "how is my knee thing going", "page_url": "/memory",
                                                  "memory_unlock": grant["token"]})
            mine.post("/api/dieter/action", json={"content": "plain question", "page_url": "/memory"})
        logged = self.db.connect().execute(
            "SELECT said, reply FROM dieter_conversations WHERE user_id = ? ORDER BY id", (self.users[0],)).fetchall()
        self.assertNotIn("knee", json.dumps([dict(r) for r in logged]))
        self.assertEqual((logged[-1]["said"], logged[-1]["reply"]), ("plain question", "A plain answer."))

        mine.post("/memory/api/lock", json={"token": grant["token"]})
        token = set_current_user_id(self.users[0])
        try:
            with memory_connector.access("chat", grant["token"]) as unlocked:
                self.assertFalse(unlocked)
        finally:
            reset_current_user_id(token)
        self.assertIn("You unlocked restricted memories", mine.get("/memory").text)


    def test_studio_057_memory_page_survives_a_part_that_fails(self):
        """Studio #57: one failing part is left out (and logged), never a bare server error."""
        mine = self.browser(0)
        store = memory_connector.store()
        with mock.patch.object(store, "access_log", side_effect=RuntimeError("boom")), \
                mock.patch("core.memory.learn.current_user_start", side_effect=RuntimeError("boom")):
            page = mine.get("/memory")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Add a note", page.text)
        with mock.patch.object(store, "notes", side_effect=RuntimeError("boom")):
            page = mine.get("/memory")
        self.assertEqual(page.status_code, 200)
        self.assertIn("couldn&#39;t load (RuntimeError)", page.text)


if __name__ == "__main__":
    unittest.main()
