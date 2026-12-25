"""Persisted, owner-bound threads for the shared Ask Deeter surface."""

import json
import secrets
import threading
import time

from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS ask_threads (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    capability TEXT NOT NULL,
    source_app TEXT NOT NULL,
    source_path TEXT DEFAULT '',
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
CREATE TABLE IF NOT EXISTS ask_turn_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, thread_id TEXT NOT NULL,
    at REAL NOT NULL, surface TEXT NOT NULL, source_app TEXT NOT NULL,
    chosen_provider TEXT DEFAULT '', route TEXT DEFAULT 'none', actual_model TEXT DEFAULT '',
    companion_reachable INTEGER DEFAULT 0, first_token_ms INTEGER, total_ms INTEGER NOT NULL,
    full_render_ms INTEGER, stage_ms TEXT DEFAULT '{}', outcome TEXT NOT NULL, reason TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ask_turn_log_owner ON ask_turn_log (user_id, id DESC);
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
CREATE TABLE IF NOT EXISTS ask_action_previews (
    token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, thread_id TEXT NOT NULL,
    thread_version INTEGER NOT NULL, action_type TEXT NOT NULL, payload TEXT NOT NULL,
    source_path TEXT NOT NULL, expires_at REAL NOT NULL, result TEXT DEFAULT '', created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ask_action_previews_owner ON ask_action_previews (user_id, thread_id, created_at DESC);
"""

MAX_THREADS = 30
MAX_MESSAGES = 60
MAX_TEXT = 12_000
_action_lock = threading.Lock()


class ThreadNotFound(LookupError):
    pass


class ThreadStore:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.executescript(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ask_threads)").fetchall()}
        if "surface" not in columns:
            conn.execute("ALTER TABLE ask_threads ADD COLUMN surface TEXT DEFAULT 'full_page'")
        turn_columns = {row[1] for row in conn.execute("PRAGMA table_info(ask_turn_log)").fetchall()}
        if "full_render_ms" not in turn_columns:
            conn.execute("ALTER TABLE ask_turn_log ADD COLUMN full_render_ms INTEGER")
        if "stage_ms" not in turn_columns:
            conn.execute("ALTER TABLE ask_turn_log ADD COLUMN stage_ms TEXT DEFAULT '{}'")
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

    def create(self, capability, source_app, source_path, provider="", model="", surface="full_page"):
        owner, now = self._owner(), time.time()
        thread_id = secrets.token_urlsafe(18)
        conn = self._conn()
        conn.execute(
            "INSERT INTO ask_threads (id,user_id,capability,source_app,source_path,provider,model,surface,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (thread_id, owner, capability, source_app, source_path[:500], provider, model,
             "dock" if surface == "dock" else "full_page", now, now),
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

    def list(self, capability=None):
        where = "user_id=? AND deleted=0"
        params = [self._owner()]
        if capability:
            where += " AND capability=?"
            params.append(str(capability))
        params.append(MAX_THREADS)
        rows = self._conn().execute(
            f"SELECT * FROM ask_threads WHERE {where} ORDER BY updated_at DESC LIMIT ?",
            params,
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

    def record_turn(self, thread, *, route="none", actual_model="", companion_reachable=False,
                    first_token_ms=None, total_ms=0, stage_ms=None, outcome, reason=""):
        """Save operational metadata only; prompts and answers never enter this table."""
        owner = self._owner()
        conn = self._conn()
        cursor = conn.execute(
            "INSERT INTO ask_turn_log (user_id,thread_id,at,surface,source_app,chosen_provider,route,"
            "actual_model,companion_reachable,first_token_ms,total_ms,stage_ms,outcome,reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (owner, thread["id"], time.time(), thread.get("surface") or "full_page",
             thread.get("source_app") or "", thread.get("provider") or "", route, actual_model,
             int(bool(companion_reachable)), first_token_ms, max(0, int(total_ms)),
             json.dumps(stage_ms or {}, sort_keys=True), outcome,
             str(reason or "")[:200]),
        )
        conn.execute("DELETE FROM ask_turn_log WHERE user_id=? AND id <= "
                     "(SELECT MAX(id) FROM ask_turn_log WHERE user_id=?) - 200", (owner, owner))
        self.db._commit()
        return cursor.lastrowid

    def finalize_answer(self, thread, text, metadata, *, route, actual_model,
                        companion_reachable=False, first_token_ms=None, total_ms=0, stage_ms=None):
        """Persist the final message, ready state, and turn timing in one commit."""
        owner, now = self._owner(), time.time()
        conn = self._conn()
        clean = str(text or "").strip()
        if not clean or len(clean) > MAX_TEXT:
            raise ValueError("Conversation message is invalid or too large.")
        conn.execute(
            "INSERT INTO ask_thread_messages (thread_id,user_id,role,text,metadata,created_at) VALUES (?,?,?,?,?,?)",
            (thread["id"], owner, "assistant", clean, json.dumps(metadata or {}), now),
        )
        count = conn.execute("SELECT COUNT(*) FROM ask_thread_messages WHERE thread_id=?", (thread["id"],)).fetchone()[0]
        if count > MAX_MESSAGES:
            conn.execute(
                "DELETE FROM ask_thread_messages WHERE id IN (SELECT id FROM ask_thread_messages "
                "WHERE thread_id=? ORDER BY id LIMIT ?)", (thread["id"], count - MAX_MESSAGES),
            )
        conn.execute(
            "UPDATE ask_threads SET status='ready',updated_at=?,version=version+1 WHERE id=? AND user_id=?",
            (now, thread["id"], owner),
        )
        cursor = conn.execute(
            "INSERT INTO ask_turn_log (user_id,thread_id,at,surface,source_app,chosen_provider,route,"
            "actual_model,companion_reachable,first_token_ms,total_ms,stage_ms,outcome,reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (owner, thread["id"], now, thread.get("surface") or "full_page",
             thread.get("source_app") or "", thread.get("provider") or "", route, actual_model,
             int(bool(companion_reachable)), first_token_ms, max(0, int(total_ms)),
             json.dumps(stage_ms or {}, sort_keys=True), "answered", ""),
        )
        conn.execute("DELETE FROM ask_turn_log WHERE user_id=? AND id <= "
                     "(SELECT MAX(id) FROM ask_turn_log WHERE user_id=?) - 200", (owner, owner))
        self.db._commit()
        return cursor.lastrowid

    def record_render(self, thread_id, turn_id, full_render_ms, first_visible_ms=None):
        conn = self._conn()
        owner = self._owner()
        row = conn.execute(
            "SELECT stage_ms FROM ask_turn_log WHERE id=? AND thread_id=? AND user_id=? AND outcome='answered'",
            (int(turn_id), thread_id, owner),
        ).fetchone()
        if not row:
            return False
        stages = json.loads(row["stage_ms"] or "{}")
        if first_visible_ms is not None:
            stages["first_visible_ms"] = max(0, int(first_visible_ms))
        cursor = conn.execute(
            "UPDATE ask_turn_log SET full_render_ms=?, stage_ms=? "
            "WHERE id=? AND thread_id=? AND user_id=? AND outcome='answered'",
            (max(0, int(full_render_ms)), json.dumps(stages, sort_keys=True), int(turn_id), thread_id, owner),
        )
        self.db._commit()
        return cursor.rowcount == 1

    def recent_turns(self, limit=30):
        rows = self._conn().execute(
            "SELECT at,surface,source_app,chosen_provider,route,actual_model,companion_reachable,"
            "first_token_ms,total_ms,full_render_ms,stage_ms,outcome,reason FROM ask_turn_log "
            "WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (self._owner(), max(1, min(int(limit), 200))),
        ).fetchall()
        return [{**dict(row), "stage_ms": json.loads(row["stage_ms"] or "{}"),
                 "when": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(row["at"])) + " UTC",
                 "companion_reachable": bool(row["companion_reachable"])} for row in rows]

    def create_action_preview(self, thread_id, action_type, payload, ttl=600):
        thread, owner, now = self.get(thread_id), self._owner(), time.time()
        token = secrets.token_urlsafe(24)
        self._conn().execute(
            "INSERT INTO ask_action_previews "
            "(token,user_id,thread_id,thread_version,action_type,payload,source_path,expires_at,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (token, owner, thread["id"], thread["version"], action_type,
             json.dumps(payload, sort_keys=True), thread["source_path"], now + ttl, now),
        )
        self.db._commit()
        return token

    def action_preview(self, thread_id, token):
        thread, owner = self.get(thread_id), self._owner()
        row = self._conn().execute(
            "SELECT * FROM ask_action_previews WHERE token=? AND thread_id=? AND user_id=?",
            (str(token), thread["id"], owner),
        ).fetchone()
        if not row:
            raise ThreadNotFound()
        item = self._dict(row)
        item["payload"] = json.loads(item["payload"])
        item["result"] = json.loads(item["result"]) if item["result"] else None
        return thread, item

    def confirm_action(self, thread_id, token, apply):
        """Serialize confirmation; retries return the first result and never call apply twice."""
        with _action_lock:
            thread, preview = self.action_preview(thread_id, token)
            if preview["result"]:
                return preview["result"], False
            if preview["expires_at"] < time.time():
                raise ValueError("That preview expired. Review the request again.")
            if (thread["version"] != preview["thread_version"] or
                    thread["source_path"] != preview["source_path"]):
                raise ValueError("That conversation changed. Review the request again.")
            result = apply(thread, preview["payload"], preview["token"])
            self._conn().execute(
                "UPDATE ask_action_previews SET result=? WHERE token=? AND user_id=? AND result=''",
                (json.dumps(result, sort_keys=True), preview["token"], self._owner()),
            )
            self.db._commit()
            return result, True

