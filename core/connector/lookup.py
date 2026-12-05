"""Look anything up in Dieter's database, read-only, for Dieter's owner: data_tables lists what's there, data_query
runs a SELECT. Every app's tools cover the everyday questions; these are for the rest ("how many recipes have I
cooked twice?", "which shoes have the most miles?", "what did I ask Dieter last week?").

How it stays safe:
- Owner only (an active admin account), like Trainer's AI tools: Strava's terms keep other people's runs away from AI.
- Read-only: a separate read-only connection, and an authorizer that allows only SELECTs.
- His rows only: each table is replaced by a temporary view of the same name holding just his rows (by user_id,
  athlete_id, coach_id or owner_id, or through a parent row he owns, e.g. a project's notes). Queries can't reach the
  real tables, and a table Dieter can't tie to him isn't offered at all.
- No secrets: password hashes, sign-in tokens and API keys are left out of every view.
"""

import re
import sqlite3
import time

from core.connector.tools import Tool, ToolError, ToolSet
from database import get_current_user_id

_state = {"db": None}

OWNER_COLUMNS = ("user_id", "athlete_id", "coach_id", "owner_id")
# Never offered: accounts, sessions and sign-in plumbing.
# dieter_memory*: memory has its own tools, which enforce private and restricted levels (core/memory).
SKIP_TABLES = re.compile(r"^(sqlite_.*|users|user_sessions|oauth_.*|app_migrations|tr_coros_tokens|dieter_memory.*)$")
# Never shown, in any table.
SECRET_COLUMNS = re.compile(r"(token|secret|password|passcode|hash|api_key|cookie|refresh|access_code)", re.I)
MAX_ROWS = 200
MAX_TEXT = 2000
MAX_SECONDS = 5

CHAT_NOTES = """Everything else: data_tables and data_query read anything in Dieter's database that's his (read-only; his
rows only; secrets left out). Use the apps' own tools first; when none answers a question about his own data, call
data_tables (once) to see the tables and columns, then data_query with one SQLite SELECT. Don't show him SQL unless he
asks."""


def configure(db):
    _state["db"] = db


def _owner(user_id):
    db = _state["db"]
    row = db.get_user_by_id(user_id) if db and user_id else None
    row = dict(row) if row else {}
    return row.get("role") == "admin" and row.get("status", "active") == "active"


def _user():
    user = get_current_user_id()
    if not user:
        raise ToolError("Sign in first.")
    if not _owner(user):
        raise ToolError("Looking through all of Dieter's data is only for Dieter's owner.")
    return int(user)


def _columns(conn, table):
    return [r[1] for r in conn.execute(f'PRAGMA main.table_info("{table}")').fetchall()]


def plan_views(conn, user_id):
    """{table: (shown columns, WHERE clause)} for every table he owns rows in, and {table: why not} for the rest."""
    tables = [r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type = 'table' ORDER BY name")]
    cols = {t: _columns(conn, t) for t in tables if not SKIP_TABLES.match(t)}
    owned, skipped = {}, {}
    for t, c in cols.items():
        mine = [o for o in OWNER_COLUMNS if o in c]
        if mine:
            owned[t] = " OR ".join(f'"{o}" = {user_id}' for o in mine)
    # One level down: a row whose <parent>_id points at a row he owns (a project's notes, a plan's dishes).
    for t, c in cols.items():
        if t in owned:
            continue
        for col in c:
            if not col.endswith("_id"):
                continue
            stem = col[:-3]
            parent = next((p for p in (stem, stem + "s", stem + "es") if p in owned and p != t), None)
            if parent:
                owned[t] = f'"{col}" IN (SELECT id FROM main."{parent}" WHERE {owned[parent]})'
                break
        else:
            skipped[t] = "not tied to an owner"
    views = {}
    for t, where in owned.items():
        shown = [c for c in cols[t] if not SECRET_COLUMNS.search(c)]
        if shown:
            views[t] = (shown, where)
    return views, skipped


def _connect(user_id):
    """A read-only connection where each of his tables is a view of his rows, and nothing else can be read."""
    path = _state["db"].db_path
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    views, _ = plan_views(conn, user_id)
    for t, (shown, where) in views.items():
        cols = ", ".join(f'"{c}"' for c in shown)
        # Make SQLite read a real column of every row (always true): when the owner column is also the row number
        # (tr_settings), counting rows reads no column and the authorizer refuses it.
        probe = next((c for c in shown if c not in OWNER_COLUMNS), shown[0])
        conn.execute(f'CREATE TEMP VIEW "{t}" AS SELECT {cols} FROM main."{t}" '
                     f"WHERE ({where}) AND typeof(\"{probe}\") <> ''")
    mine = set(views)

    def allow(action, arg1, arg2, dbname, source):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if dbname == "temp" and arg1 in mine:
                return sqlite3.SQLITE_OK
            if dbname == "main" and source in mine:       # inside one of his views
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_DENY

    conn.set_authorizer(allow)
    return conn, views


def tables(args):
    """His tables: name, columns (secrets left out) and how many rows are his."""
    user = _user()
    conn, views = _connect(user)
    try:
        out, failed = [], []
        for t, (shown, _) in sorted(views.items()):
            try:
                count = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.DatabaseError:   # one table that won't count shouldn't lose the whole list
                failed.append(t)
                continue
            if count or args.get("include_empty"):
                out.append({"table": t, "rows": count, "columns": shown})
        note = ("Only your rows; secrets (passwords, tokens) aren't included. "
                "Query with data_query (SQLite SELECT).")
        if failed:
            note += " Left out because they wouldn't count: " + ", ".join(failed) + "."
        return {"tables": out, "note": note}
    finally:
        conn.close()


def query(args):
    """One read-only SELECT over his tables: up to MAX_ROWS rows."""
    user = _user()
    sql = str(args.get("sql") or "").strip().rstrip(";").strip()
    if not sql:
        raise ToolError("Give one SQLite SELECT, like: SELECT name, miles FROM trainer_shoes ORDER BY miles DESC.")
    if ";" in sql:
        raise ToolError("One statement at a time.")
    if not re.match(r"^(select|with)\b", sql, re.I):
        raise ToolError("Only SELECT (or WITH ... SELECT): this is read-only.")
    conn, _ = _connect(user)
    started = time.monotonic()
    conn.set_progress_handler(lambda: 1 if time.monotonic() - started > MAX_SECONDS else 0, 10000)
    try:
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(MAX_ROWS + 1)
        except sqlite3.DatabaseError as exc:
            text = str(exc)
            if "not authorized" in text or "interrupted" in text:
                text = ("That reaches outside your rows, or tries to change something, or ran too long. "
                        "Read from the tables data_tables lists.") if "interrupted" not in text else \
                    f"That query ran past {MAX_SECONDS} seconds: narrow it down."
            raise ToolError(f"The query didn't run: {text}") from None
        names = [d[0] for d in cur.description or []]

        def cell(v):
            if isinstance(v, bytes):
                return f"<{len(v)} bytes>"
            if isinstance(v, str) and len(v) > MAX_TEXT:
                return v[:MAX_TEXT] + "…"
            return v
        out = [{n: cell(v) for n, v in zip(names, r)} for r in rows[:MAX_ROWS]]
        return {"columns": names, "rows": out, "more_rows": len(rows) > MAX_ROWS}
    finally:
        conn.close()


def tools():
    return ToolSet("data", [
        Tool("data_tables", "His data in Dieter: tables",
             "Every table in Dieter's database that holds his rows, with its columns and how many rows are his "
             "(secrets left out). For questions no app tool answers. include_empty: list empty tables too.",
             tables, {"include_empty": {"type": "boolean"}}, read_only=True),
        Tool("data_query", "Look something up in his data",
             "Run one read-only SQLite SELECT over the tables data_tables lists; only his rows are visible. Up to "
             f"{MAX_ROWS} rows; long text is cut at {MAX_TEXT} characters.",
             query, {"sql": {"type": "string", "description": "One SQLite SELECT (or WITH ... SELECT)."}},
             ("sql",), read_only=True),
    ])
