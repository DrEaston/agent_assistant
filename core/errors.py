"""A short log of Dieter's own errors, for Claude to read through Studio (studio_recent_errors), so a problem on the
live site can be found without Cloud Run's logs.

Each entry: when, where it happened (a page or tool), the kind of error, and the last few lines of code it went
through. Never arguments, form values or note text: only the message of code-level errors (a missing key or table,
a wrong type), which name code, not data. Kept to the newest KEEP entries. Additive table, made on first use.
"""

import sqlite3
import time
import traceback

KEEP = 200
CODE_ERRORS = (KeyError, AttributeError, TypeError, NameError, ImportError, IndexError, sqlite3.Error)
_state = {"db": None, "ready": False}

SCHEMA = """CREATE TABLE IF NOT EXISTS dieter_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL,
    place TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    message TEXT DEFAULT '',
    code TEXT DEFAULT ''
)"""


def configure(db):
    _state["db"] = db


def _conn():
    conn = _state["db"].connect()
    if not _state["ready"]:
        conn.execute(SCHEMA)
        _state["ready"] = True
    return conn


def record(place, exc):
    """Note an error. Never raises."""
    frames = traceback.extract_tb(exc.__traceback__)
    code = " < ".join(f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}" for f in reversed(frames[-5:]))
    message = str(exc)[:200] if isinstance(exc, CODE_ERRORS) else ""
    print(f"Error at {place}: {type(exc).__name__} {message} [{code}]")
    if _state["db"] is None:
        return
    try:
        conn = _conn()
        conn.execute("INSERT INTO dieter_errors (at, place, kind, message, code) VALUES (?, ?, ?, ?, ?)",
                     (time.time(), str(place)[:200], type(exc).__name__, message, code[:600]))
        conn.execute("DELETE FROM dieter_errors WHERE id <= (SELECT MAX(id) FROM dieter_errors) - ?", (KEEP,))
        _state["db"]._commit()
    except Exception as inner:
        print(f"Warning: couldn't log an error: {inner!r}")


def note(place, message):
    """Note something that isn't an error (like why Always on started nothing), so studio_recent_errors shows it
    too. Plain text with ids only, never his data. Never raises."""
    print(f"Note at {place}: {message}")
    if _state["db"] is None:
        return
    try:
        conn = _conn()
        conn.execute("INSERT INTO dieter_errors (at, place, kind, message, code) VALUES (?, ?, 'Note', ?, '')",
                     (time.time(), str(place)[:200], str(message)[:200]))
        conn.execute("DELETE FROM dieter_errors WHERE id <= (SELECT MAX(id) FROM dieter_errors) - ?", (KEEP,))
        _state["db"]._commit()
    except Exception as inner:
        print(f"Warning: couldn't log a note: {inner!r}")


def recent(limit=30):
    rows = _conn().execute("SELECT * FROM dieter_errors ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"when": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["at"])) + " UTC", "where": r["place"],
             "kind": r["kind"], "message": r["message"], "code": r["code"]} for r in rows]
