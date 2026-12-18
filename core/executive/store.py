"""The decision log: what Dieter's Always on saw, chose and what came of it (Studio #81, docs/executive_plan.md).

Data only, for a future model to learn from; nothing reads it to decide anything yet. One row per decision: the
state seen (counts, never his text), the candidates, the one picked with a one-line reason, then later his approval or
correction, any blocker and the outcome. Everything is scoped to the signed-in user. Logging never raises.
"""

import json
import time

from database import get_current_user_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS executive_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    created_at REAL,
    policy TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    subject_id INTEGER,
    state TEXT DEFAULT '{}',
    candidates TEXT DEFAULT '[]',
    selected TEXT DEFAULT '',
    why TEXT DEFAULT '',
    executor TEXT DEFAULT '',
    build_id INTEGER,
    approval TEXT DEFAULT '',
    blocker TEXT DEFAULT '',
    outcome TEXT DEFAULT '',
    outcome_at REAL
);
CREATE INDEX IF NOT EXISTS executive_decisions_subject ON executive_decisions (user_id, kind, subject_id);
"""

OUTCOMES = ("pull_request", "asked", "failed", "finished", "no_progress")
POLICY = "always-on-rules-v1"


def _conn(db):
    conn = db.connect()
    conn.executescript(SCHEMA)  # IF NOT EXISTS: cheap, and safe after the live database is restored at startup
    return conn


def _short(text, limit=200):
    return " ".join(str(text or "").split())[:limit]


def log_decision(db, kind, subject_id, selected, candidates, why, state=None, executor="claude", build_id=None):
    """Record one pick. candidates: [{"kind", "id"}] (ids only). Returns the row id, or None if it couldn't log."""
    try:
        user = get_current_user_id()
        if not user:
            return None
        conn = _conn(db)
        cur = conn.execute(
            "INSERT INTO executive_decisions (user_id, created_at, policy, kind, subject_id, state, candidates, selected,"
            " why, executor, build_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user, time.time(), POLICY, kind, int(subject_id), json.dumps(state or {}),
             json.dumps(list(candidates or [])[:30]), _short(selected, 80), _short(why), executor, build_id))
        db._commit()
        return cur.lastrowid
    except Exception:
        return None


def set_executor(db, build_id, executor):
    """The runner that really took the build replaces the one it was offered to (Studio #215)."""
    try:
        conn = _conn(db)
        conn.execute("UPDATE executive_decisions SET executor = ? WHERE build_id = ?", (str(executor)[:40], int(build_id)))
        db._commit()
    except Exception:
        pass


def _latest_open(conn, user, kind, subject_id):
    return conn.execute("SELECT id FROM executive_decisions WHERE user_id = ? AND kind = ? AND subject_id = ?"
                        " AND outcome = '' ORDER BY id DESC LIMIT 1", (user, kind, int(subject_id))).fetchone()


def record_outcome(db, kind, subject_id, outcome, blocker="", build_id=None):
    """Close the latest open decision about this report or project. False if there was none."""
    try:
        user = get_current_user_id()
        if not user or outcome not in OUTCOMES:
            return False
        conn = _conn(db)
        row = _latest_open(conn, user, kind, subject_id)
        if not row:
            return False
        conn.execute("UPDATE executive_decisions SET outcome = ?, outcome_at = ?, blocker = ?,"
                     " build_id = COALESCE(?, build_id) WHERE id = ?",
                     (outcome, time.time(), _short(blocker), build_id, row["id"]))
        db._commit()
        return True
    except Exception:
        return False


def record_approval(db, kind, subject_id, approval):
    """His answer or correction on the decision it concerns (latest one for this subject, open or not)."""
    try:
        user = get_current_user_id()
        if not user:
            return False
        conn = _conn(db)
        row = conn.execute("SELECT id FROM executive_decisions WHERE user_id = ? AND kind = ? AND subject_id = ?"
                           " ORDER BY id DESC LIMIT 1", (user, kind, int(subject_id))).fetchone()
        if not row:
            return False
        conn.execute("UPDATE executive_decisions SET approval = ? WHERE id = ?", (_short(approval, 120), row["id"]))
        db._commit()
        return True
    except Exception:
        return False


def count(db):
    try:
        user = get_current_user_id()
        return _conn(db).execute("SELECT COUNT(*) FROM executive_decisions WHERE user_id = ?", (user,)).fetchone()[0]
    except Exception:
        return 0
