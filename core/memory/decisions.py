"""Audit data for future memory-model evaluation (Studio #83).

This records observable memory decisions, not hidden reasoning and not a second copy of memory text.  A future
export can join a live note to these events; forgetting a note therefore still removes its words everywhere.
Logging is best-effort and must never interfere with memory itself.
"""

import contextvars
import json
import time

from database import get_current_user_id


MODEL_PROVIDER = contextvars.ContextVar("memory_model_provider", default="")
MODEL_NAME = contextvars.ContextVar("memory_model_name", default="")
PROVENANCE = contextvars.ContextVar("memory_provenance", default={})

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_memory_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    at REAL NOT NULL,
    action TEXT NOT NULL,
    note_id INTEGER,
    source TEXT DEFAULT '',
    via TEXT DEFAULT '',
    model_provider TEXT DEFAULT '',
    model_name TEXT DEFAULT '',
    provenance TEXT DEFAULT '{}',
    details TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS dieter_memory_decisions_user
    ON dieter_memory_decisions (user_id, at);
CREATE INDEX IF NOT EXISTS dieter_memory_decisions_note
    ON dieter_memory_decisions (user_id, note_id, at);
"""

_ACTIONS = {"saved", "merged", "replaced", "retrieved", "corrected", "confirmed", "deleted"}


def _conn(db):
    """Make the additive decision schema ready, including columns added after #83 shipped."""
    conn = db.connect()
    conn.executescript(SCHEMA)
    have = {row[1] for row in conn.execute("PRAGMA table_info(dieter_memory_decisions)")}
    if "corrects_decision_id" not in have:
        conn.execute("ALTER TABLE dieter_memory_decisions ADD COLUMN corrects_decision_id INTEGER")
        db._commit()
    return conn


def record(db, action, note_id=None, source="", via="", details=None, model_provider=None, model_name=None,
           corrects_decision_id=None):
    """Record one observable decision. Returns its id, or None if logging was unavailable."""
    try:
        user = get_current_user_id()
        if not user or action not in _ACTIONS:
            return None
        conn = _conn(db)
        cur = conn.execute(
            "INSERT INTO dieter_memory_decisions (user_id, at, action, note_id, source, via, model_provider, "
            "model_name, provenance, details, corrects_decision_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user, time.time(), action, note_id, str(source or "")[:80], str(via or "")[:40],
             str(MODEL_PROVIDER.get() if model_provider is None else model_provider)[:40],
             str(MODEL_NAME.get() if model_name is None else model_name)[:120],
             json.dumps(PROVENANCE.get() or {}, sort_keys=True), json.dumps(details or {}, sort_keys=True),
             int(corrects_decision_id) if corrects_decision_id else None))
        db._commit()
        return cur.lastrowid
    except Exception:
        return None


def list_events(db, limit=100):
    """Tests and future exports: the signed-in person's events, newest first."""
    try:
        user = get_current_user_id()
        if not user:
            return []
        conn = _conn(db)
        rows = conn.execute("SELECT * FROM dieter_memory_decisions WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                            (user, max(1, min(int(limit), 1000)))).fetchall()
        return [dict(r, provenance=json.loads(r["provenance"] or "{}"),
                     details=json.loads(r["details"] or "{}")) for r in rows]
    except Exception:
        return []


def latest_change(db, note_id):
    """The latest decision that established a note's current state, for correction-pair tracking."""
    try:
        user = get_current_user_id()
        if not user:
            return None
        row = _conn(db).execute(
            "SELECT id FROM dieter_memory_decisions WHERE user_id = ? AND note_id = ? "
            "AND action IN ('saved', 'merged', 'replaced', 'corrected', 'confirmed') ORDER BY id DESC LIMIT 1",
            (user, int(note_id)),
        ).fetchone()
        return row["id"] if row else None
    except Exception:
        return None
