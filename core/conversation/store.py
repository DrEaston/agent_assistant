"""Persisted, owner-bound threads for the shared Ask Deeter surface."""

import json
import secrets
import time

from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS ask_threads (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    capability TEXT NOT NULL,
    source_app TEXT NOT NULL,
    source_path TEXT DEFAULT '',
    context_grant TEXT DEFAULT '',
    provider TEXT DEFAULT '',
    model TEXT DEFAULT '',
    title TEXT DEFAULT '',
    status TEXT DEFAULT 'ready',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    deleted INTEGER DEFAULT 0,
    version INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ask_threads_owner ON ask_threads (user_id, deleted, updated_at);
CREATE TABLE IF NOT EXISTS ask_thread_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    metadata TEXT DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ask_messages_thread ON ask_thread_messages (thread_id, user_id, id);
"""

MAX_THREADS = 30
MAX_MESSAGES = 60
MAX_TEXT = 12_000


class ThreadNotFound(LookupError):
    pass


class ThreadStore:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.executescript(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ask_threads)").fetchall()}
        if "context_grant" not in columns:
            conn.execute("ALTER TABLE ask_threads ADD COLUMN context_grant TEXT DEFAULT ''")
        return conn

    @staticmethod
    def _owner():
        owner = get_current_user_id()
        if not owner:
            raise ThreadNotFound()
        return owner

    @staticmethod
    def _dict(row):
        return dict(row) if row else None

    def create(self, capability, source_app, source_path, provider="", model="", context_grant=""):
        owner, now = self._owner(), time.time()
        thread_id = secrets.token_urlsafe(18)
        conn = self._conn()
        conn.execute(
            "INSERT INTO ask_threads (id,user_id,capability,source_app,source_path,context_grant,provider,model,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (thread_id, owner, capability, source_app, source_path[:500], context_grant[:1000], provider, model, now, now),
        )
        old = conn.execute(
            "SELECT id FROM ask_threads WHERE user_id=? AND deleted=0 ORDER BY updated_at DESC LIMIT -1 OFFSET ?",
            (owner, MAX_THREADS),
        ).fetchall()
        if old:
            conn.executemany("UPDATE ask_threads SET deleted=1 WHERE id=?", [(row[0],) for row in old])
        self.db._commit()
        return self.get(thread_id)

    def get(self, thread_id):
        row = self._conn().execute(
            "SELECT * FROM ask_threads WHERE id=? AND user_id=? AND deleted=0",
            (thread_id, self._owner()),
        ).fetchone()
        if not row:
            raise ThreadNotFound()
        return self._dict(row)

    def list(self):
        rows = self._conn().execute(
            "SELECT * FROM ask_threads WHERE user_id=? AND deleted=0 ORDER BY updated_at DESC LIMIT ?",
            (self._owner(), MAX_THREADS),
        ).fetchall()
        return [self._dict(row) for row in rows]

    def messages(self, thread_id):
        thread = self.get(thread_id)
        rows = self._conn().execute(
            "SELECT id,role,text,metadata,created_at FROM ask_thread_messages "
            "WHERE thread_id=? AND user_id=? ORDER BY id DESC LIMIT ?",
            (thread["id"], self._owner(), MAX_MESSAGES),
        ).fetchall()
        return [{**self._dict(row), "metadata": json.loads(row["metadata"] or "{}")}
                for row in reversed(rows)]

    def add(self, thread_id, role, text, metadata=None):
        thread, owner = self.get(thread_id), self._owner()
        clean = str(text or "").strip()
        if role not in ("user", "assistant", "system") or not clean or len(clean) > MAX_TEXT:
            raise ValueError("Invalid message.")
        now = time.time()
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO ask_thread_messages (thread_id,user_id,role,text,metadata,created_at) VALUES (?,?,?,?,?,?)",
            (thread["id"], owner, role, clean, json.dumps(metadata or {}), now),
        )
        count = conn.execute("SELECT COUNT(*) FROM ask_thread_messages WHERE thread_id=?", (thread["id"],)).fetchone()[0]
        if count > MAX_MESSAGES:
            conn.execute(
                "DELETE FROM ask_thread_messages WHERE id IN (SELECT id FROM ask_thread_messages "
                "WHERE thread_id=? ORDER BY id LIMIT ?)", (thread["id"], count - MAX_MESSAGES),
            )
        title = thread["title"] or (clean[:72] if role == "user" else "")
        conn.execute("UPDATE ask_threads SET title=?,updated_at=?,version=version+1 WHERE id=? AND user_id=?",
                     (title, now, thread["id"], owner))
        self.db._commit()
        return cur.lastrowid

    def update_route(self, thread_id, provider, model):
        thread, owner = self.get(thread_id), self._owner()
        self._conn().execute(
            "UPDATE ask_threads SET provider=?,model=?,updated_at=?,version=version+1 WHERE id=? AND user_id=?",
            (provider, model, time.time(), thread["id"], owner),
        )
        self.db._commit()

    def set_status(self, thread_id, status):
        thread, owner = self.get(thread_id), self._owner()
        self._conn().execute("UPDATE ask_threads SET status=?,updated_at=? WHERE id=? AND user_id=?",
                             (status, time.time(), thread["id"], owner))
        self.db._commit()

