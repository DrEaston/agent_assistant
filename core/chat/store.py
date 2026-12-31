"""Saved conversations for the Chat page (docs/chat_plan.md). One person's own, always (get_current_user_id).

Kept until he deletes one. A message sent while restricted memories were unlocked is kept encrypted (the same key as
restricted memory notes, core/memory/crypto.py); without the key it isn't kept at all, only that it was private.
Tables are made on first use, never at import (the live database is restored after the code loads).
"""

import json
import time

from database import get_current_user_id

from core.memory import crypto

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL,
    deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dieter_chats_user ON dieter_chats (user_id, deleted, updated_at);
CREATE TABLE IF NOT EXISTS dieter_chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT DEFAULT '',
    secret_text TEXT DEFAULT '',
    private INTEGER DEFAULT 0,
    client_id TEXT DEFAULT '',
    actions TEXT DEFAULT '',
    at REAL
);
CREATE INDEX IF NOT EXISTS dieter_chat_messages_chat ON dieter_chat_messages (chat_id, id);
"""

MAX_TEXT = 8000
TITLE_CHARS = 60
PRIVATE = "(private: sent while restricted memories were unlocked)"


class NotFound(Exception):
    pass


def _title(text):
    words = " ".join(str(text or "").split())
    return words if len(words) <= TITLE_CHARS else words[:TITLE_CHARS - 1].rsplit(" ", 1)[0] + "…"


class ChatStore:
    def __init__(self, db):
        self.db = db
        self._ready = False

    def _conn(self):
        """The connection, with the tables made on first use (not at start-up: see the module note)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def _user(self):
        user_id = get_current_user_id()
        if not user_id:
            raise NotFound("Not signed in.")
        return user_id

    def chats(self, limit=100):
        rows = self._conn().execute(
            "SELECT id, title, created_at, updated_at FROM dieter_chats WHERE user_id = ? AND deleted = 0 "
            "ORDER BY updated_at DESC, id DESC LIMIT ?", (self._user(), limit)).fetchall()
        return [dict(r) for r in rows]

    def chat(self, chat_id):
        row = self._conn().execute(
            "SELECT id, title, created_at, updated_at FROM dieter_chats WHERE id = ? AND user_id = ? AND deleted = 0",
            (int(chat_id), self._user())).fetchone()
        if not row:
            raise NotFound("That conversation isn't here.")
        return dict(row)

    def create(self, title=""):
        now = time.time()
        conn = self._conn()
        cur = conn.execute("INSERT INTO dieter_chats (user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                           (self._user(), _title(title), now, now))
        self.db._commit()
        return self.chat(cur.lastrowid)

    def delete(self, chat_id):
        chat = self.chat(chat_id)
        conn = self._conn()
        conn.execute("DELETE FROM dieter_chat_messages WHERE chat_id = ?", (chat["id"],))
        conn.execute("UPDATE dieter_chats SET deleted = 1, title = '' WHERE id = ?", (chat["id"],))
        self.db._commit()

    def add(self, chat_id, role, text, private=False, client_id="", actions=None):
        chat = self.chat(chat_id)
        text = str(text or "")[:MAX_TEXT]
        secret = ""
        if private:
            secret = crypto.encrypt(text) if crypto.available() else ""
            text = ""
        now = time.time()
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO dieter_chat_messages (chat_id, user_id, role, text, secret_text, private, client_id, "
            "actions, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (chat["id"], self._user(), role, text, secret, 1 if private else 0, str(client_id or "")[:64],
             json.dumps(actions or []), now))
        title = chat["title"]
        if not title and role == "user":
            title = PRIVATE[:TITLE_CHARS] if private else _title(text)
        conn.execute("UPDATE dieter_chats SET updated_at = ?, title = ? WHERE id = ?", (now, title, chat["id"]))
        self.db._commit()
        return cur.lastrowid

    def messages(self, chat_id, limit=500):
        chat = self.chat(chat_id)
        rows = self._conn().execute(
            "SELECT id, role, text, secret_text, private, client_id, actions, at FROM dieter_chat_messages "
            "WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (chat["id"], limit)).fetchall()
        out = []
        corrections = None
        for r in reversed(rows):
            text = r["text"]
            actions = json.loads(r["actions"] or "[]")
            if r["private"]:
                text = crypto.decrypt(r["secret_text"]) or PRIVATE
            elif (r["role"] == "assistant" and isinstance(actions, list) and actions
                  and isinstance(actions[0], dict) and actions[0].get("type") == "build"):
                # Older generated replies lack a build id. Match only the stock failure message
                # immediately following its attempt, never a user's text or an ordinary reply.
                if corrections is None:
                    conn = self._conn()
                    corrections = {}
                    if "recovery_note" in {c[1] for c in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                        corrections = {b["id"]: b for b in conn.execute(
                            "SELECT id,finished_at,recovery_note FROM dieter_chat_builds "
                            "WHERE user_id=? AND chat_id=? AND recovery_note!=''", (self._user(), chat_id))}
                number = actions[0].get("build_id")
                if isinstance(number, int) and number in corrections:
                    text = corrections[number]["recovery_note"]
                elif not number and "Nothing was merged" in text:
                    matches = [b for b in corrections.values() if b["finished_at"]
                               and 0 <= r["at"] - b["finished_at"] <= 2]
                    if len(matches) == 1:
                        text = matches[0]["recovery_note"]
            out.append({"id": r["id"], "role": r["role"], "text": text, "private": bool(r["private"]),
                        "client_id": r["client_id"], "actions": actions, "at": r["at"]})
        return out

    def answered(self, chat_id, client_id):
        """A message he already sent (the page resends after a lost connection): its answer, if it has one."""
        if not client_id:
            return None
        msgs = self.messages(chat_id)
        for i, m in enumerate(msgs):
            if m["role"] == "user" and m["client_id"] == client_id:
                nxt = msgs[i + 1] if i + 1 < len(msgs) else None
                return {"sent": True, "reply": nxt["text"] if nxt and nxt["role"] == "assistant" else None,
                        "do": nxt["actions"] if nxt and nxt["role"] == "assistant" else []}
        return None
