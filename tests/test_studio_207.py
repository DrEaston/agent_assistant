"""Studio #207: what one assistant tells Dieter, another can read back, correct and delete. Made-up facts only."""

import json
import os
import secrets
import unittest
import uuid
import warnings
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from core.connector import oauth
from core.memory import crypto, decisions
from database import reset_current_user_id, set_current_user_id

FACT = {"text": "The synthetic test project uses blue folders", "speaker": "user", "type": "decision",
        "certainty": "sure", "area": "project:synthetic test", "level": "standard"}


class Studio207ContinuityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api, cls.db = api, api.db
        cls.auth = oauth.OAuth(cls.db, lambda uid: dict(cls.db.get_user_by_id(uid) or {}) or None)

    def setUp(self):
        key = mock.patch.dict(os.environ, {crypto.ENV: crypto.new_key()})
        key.start()
        self.addCleanup(key.stop)
        self.users, self.tokens = [], {}
        for name in ("Continuity Owner", "Someone Else"):
            user_id = self.db.create_user(f"c207-{uuid.uuid4().hex[:8]}@example.com", name, "x", "member")
            conn = self.db.connect()
            conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user_id,))
            conn.commit()
            self.users.append(user_id)
        # Each assistant connects as the same person with its own sign-in.
        for client in ("chatgpt", "claude", "duet"):
            self.tokens[client] = self.auth.issue(f"{client}-207", self.users[0], "dieter")["access_token"]
        self.tokens["other"] = self.auth.issue("claude-207-other", self.users[1], "dieter")["access_token"]

    def tool(self, who, tool_name, **arguments):
        answer = TestClient(self.api.app).post(
            "/mcp", headers={"Authorization": f"Bearer {self.tokens[who]}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": tool_name, "arguments": arguments}}).json()["result"]
        text = answer["content"][0]["text"]
        return {"error": text} if answer["isError"] else json.loads(text)

    def submit(self, who, source, items, model="", date="2026-12-12"):
        return self.tool(who, "chat_update_submit", source=source, date=date, summary="Synthetic test fact",
                         items=items, model=model)

    def test_studio_207_chatgpt_fact_reaches_claude_and_a_claude_correction_reaches_chatgpt(self):
        saved = self.submit("chatgpt", "chatgpt", [FACT], model="gpt-test")
        self.assertEqual(saved["items"][0]["status"], "saved")
        seen = self.tool("claude", "chat_update_list", area="project:synthetic test")["items"]
        self.assertEqual([i["text"] for i in seen], [FACT["text"]])
        self.assertEqual((seen[0]["from"], seen[0]["model"], seen[0]["date"], seen[0]["said_by"]),
                         ("ChatGPT", "gpt-test", "2026-12-12", "Curtis"))
        fix = dict(FACT, text="The synthetic test project uses green folders", corrects=seen[0]["item_id"])
        corrected = self.submit("claude", "claude", [fix], model="claude-test", date="2026-12-13")
        self.assertEqual(corrected["items"][0]["status"], "saved")
        back = self.tool("chatgpt", "chat_update_list", query="synthetic folders")["items"]
        self.assertEqual([(i["text"], i["from"], i["corrects_item_id"]) for i in back],
                         [(fix["text"], "Claude", seen[0]["item_id"])])
        # Nobody else sees it.
        self.assertEqual(self.tool("other", "chat_update_list")["items"], [])

    def test_studio_207_duet_is_a_source_with_its_model_recorded(self):
        saved = self.submit("duet", "duet", [dict(FACT, text="Synthetic fact from the Duet lane")],
                            model="claude-duet-test")
        self.assertEqual((saved["source"], saved["model"]), ("Claude Duet", "claude-duet-test"))
        note = self.tool("duet", "memory_remember", text="Synthetic Duet note", kind="ongoing", assistant="duet",
                         model="claude-duet-test")
        self.assertEqual(note["from"], "Claude Duet")
        token = set_current_user_id(self.users[0])
        try:
            events = decisions.list_events(self.db, limit=10)
        finally:
            reset_current_user_id(token)
        written = [(e["source"], e["model_name"]) for e in events if e["action"] == "saved"]
        self.assertIn(("duet", "claude-duet-test"), written)

    def test_studio_207_suggestions_stay_suggestions_and_private_items_stay_out(self):
        self.submit("chatgpt", "chatgpt", [
            dict(FACT, text="Maybe try red folders on the synthetic project", speaker="assistant"),
            dict(FACT, text="Synthetic private detail", level="private"),
            dict(FACT, text="Synthetic restricted detail", level="restricted")])
        listed = self.tool("claude", "chat_update_list")
        self.assertEqual([(i["text"], i["status"], i["said_by"]) for i in listed["items"]],
                         [("Maybe try red folders on the synthetic project", "suggested",
                           "assistant (a suggestion, not his)")])
        self.assertEqual(listed["not_shown_private_or_restricted"], 2)
        found = self.tool("claude", "chat_update_list", query="restricted detail")
        self.assertEqual(found["items"], [])

    def test_studio_207_a_deleted_item_is_gone_and_is_not_saved_again(self):
        item = self.submit("chatgpt", "chatgpt", [FACT])["items"][0]
        self.assertEqual(self.tool("other", "chat_update_forget", item_id=item["item_id"]).get("deleted"), None)
        gone = self.tool("claude", "chat_update_forget", item_id=item["item_id"])
        self.assertTrue(gone["deleted"])
        self.assertEqual(self.tool("chatgpt", "chat_update_list")["items"], [])
        again = self.submit("claude", "claude", [FACT])
        self.assertEqual(again["items"][0]["status"], "deleted_before")
        self.assertEqual(self.tool("chatgpt", "chat_update_list")["items"], [])
        token = set_current_user_id(self.users[0])
        try:
            row = self.db.connect().execute(
                "SELECT text, secret_text, text_hash FROM dieter_chat_update_items WHERE id = ?",
                (item["item_id"],)).fetchone()
        finally:
            reset_current_user_id(token)
        self.assertEqual((row["text"], row["secret_text"]), ("", ""))
        self.assertTrue(row["text_hash"])

    def test_studio_207_a_claude_export_imports_once_and_says_where_it_came_from(self):
        export = json.dumps({"notes": [
            {"id": "s-1", "kind": "about", "text": "Synthetic: likes green folders", "source": "Claude summary"},
            {"id": "s-2", "kind": "ongoing", "text": "Synthetic: Duet lane test fact", "source": "Claude Duet summary"},
            {"id": "s-3", "kind": "about", "text": "Synthetic: likes yellow folders"}]})
        client = TestClient(self.api.app)
        session = secrets.token_urlsafe(16)
        self.db.create_session(self.users[0], self.api.hash_session_token(session),
                               (datetime.utcnow() + timedelta(days=1)).isoformat())
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        saved = client.post("/memory/import/save", data={"export_text": export})
        self.assertEqual(saved.status_code, 200)
        labels = {n["text"]: n["from"] for n in self.tool("chatgpt", "memory_list")["notes"]}
        self.assertEqual(labels, {"Synthetic: likes green folders": "Claude (imported)",
                                  "Synthetic: Duet lane test fact": "Claude Duet (imported)",
                                  "Synthetic: likes yellow folders": "ChatGPT (imported)"})
        client.post("/memory/import/save", data={"export_text": export})
        self.assertEqual(len(self.tool("claude", "memory_list")["notes"]), 3)

    def test_studio_207_tools_and_instructions_are_on_the_connector(self):
        client = TestClient(self.api.app)
        tools = client.post("/mcp", headers={"Authorization": f"Bearer {self.tokens['claude']}"},
                            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
                            ).json()["result"]["tools"]
        names = {t["name"]: t for t in tools}
        self.assertIn("chat_update_list", names)
        self.assertIn("chat_update_forget", names)
        self.assertIn("duet", names["chat_update_submit"]["inputSchema"]["properties"]["source"]["enum"])
        init = client.post("/mcp", headers={"Authorization": f"Bearer {self.tokens['claude']}"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "2025-11-25"}}).json()["result"]
        self.assertIn("chat_update_list", init["instructions"])


if __name__ == "__main__":
    unittest.main()
