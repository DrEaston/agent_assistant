"""Structured, consented summaries from conversations outside Dieter (Studio #82).

Studio #207 made them readable by the other assistants (chat_update_list), correctable (an item can say which
earlier item it corrects) and deletable (chat_update_forget leaves only a fingerprint, so it isn't sent again), and
added Claude Duet as a source and the model that wrote each update."""

import re
import time
from datetime import date

from database import get_current_user_id

from . import crypto, decisions
from .store import Invalid, clean_level, clean_text

SOURCES = {"chatgpt": "ChatGPT", "claude": "Claude", "duet": "Claude Duet",
           "gemini": "Antigravity (Gemini)"}
SPEAKERS = {"user", "assistant"}
TYPES = {"goal", "decision", "preference", "plan_change", "constraint", "question"}
CERTAINTIES = {"sure", "unsure"}
TEMPORARY = {"plan_change", "constraint"}
MAX_ITEMS = 20
MAX_SUMMARY = 500
MAX_MODEL = 80
# What another assistant gets back from chat_update_list; superseded, duplicate and deleted items stay out.
READABLE = ("saved", "check", "suggested", "conflict")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_chat_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    observed_on TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'saved'
);
CREATE INDEX IF NOT EXISTS dieter_chat_updates_user ON dieter_chat_updates (user_id, created_at);
CREATE TABLE IF NOT EXISTS dieter_chat_update_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    update_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    secret_text TEXT NOT NULL DEFAULT '',
    text_hash TEXT NOT NULL,
    speaker TEXT NOT NULL,
    item_type TEXT NOT NULL,
    expires_on TEXT NOT NULL DEFAULT '',
    certainty TEXT NOT NULL,
    area TEXT NOT NULL,
    level TEXT NOT NULL,
    status TEXT NOT NULL,
    conflict_note_id INTEGER,
    routed_to TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dieter_chat_update_items_user
    ON dieter_chat_update_items (user_id, text_hash, status);
"""
# Added after the tables first went live (Studio #207): (table, column, definition), added when missing.
COLUMNS = [("dieter_chat_updates", "model", "TEXT DEFAULT ''"),
           ("dieter_chat_update_items", "corrects_item_id", "INTEGER")]


def _one_line(value, name, maximum):
    value = " ".join(str(value or "").split())
    if not value:
        raise Invalid(f"{name} is required.")
    if len(value) > maximum:
        raise Invalid(f"{name} should be under {maximum} characters.")
    return value


def _choice(value, choices, name):
    value = str(value or "").strip().lower()
    if value not in choices:
        raise Invalid(f"{name} should be one of: {', '.join(sorted(choices))}.")
    return value


def _day(value, name="date", required=True):
    value = str(value or "").strip()
    if not value and not required:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise Invalid(f"{name} should be a date like 2026-12-07.") from None


def _same(text):
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _without_negation(text):
    return re.sub(r"\b(?:not|no longer|never|dont|doesnt|wont|cant)\b", "", _same(text)).split()


def _opposes(left, right):
    """Conservative conflict check: matching language where exactly one statement is negated."""
    neg = re.compile(r"\b(?:not|no longer|never|don't|doesn't|won't|can't)\b", re.I)
    if bool(neg.search(left)) == bool(neg.search(right)):
        return False
    a, b = set(_without_negation(left)), set(_without_negation(right))
    return len(a & b) >= 3 and len(a & b) >= min(len(a), len(b)) * .6


class UpdateStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            for table, column, definition in COLUMNS:
                have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            self.db._commit()
            self._ready = True
        return conn

    @staticmethod
    def _user():
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first: chat updates belong to one person.")
        return user

    def submit(self, source, observed_on, summary, items, model=""):
        user = self._user()
        source = _choice(source, SOURCES, "source")
        observed_on = _day(observed_on)
        summary = _one_line(summary, "summary", MAX_SUMMARY)
        model = " ".join(str(model or "").split())[:MAX_MODEL]
        if not isinstance(items, list) or not items:
            raise Invalid("items should contain at least one meaningful update.")
        if len(items) > MAX_ITEMS:
            raise Invalid(f"Send at most {MAX_ITEMS} items in one update.")
        cleaned = [self._clean_item(item) for item in items]
        conn, now = self._conn(), time.time()
        for item in cleaned:
            if item["corrects"] and not conn.execute(
                    "SELECT 1 FROM dieter_chat_update_items WHERE id = ? AND user_id = ? AND status != 'deleted'",
                    (item["corrects"], user)).fetchone():
                raise Invalid(f"corrects: there's no update item {item['corrects']} to correct.")
        cur = conn.execute("INSERT INTO dieter_chat_updates "
                           "(user_id, source, observed_on, summary, created_at, model) VALUES (?, ?, ?, ?, ?, ?)",
                           (user, source, observed_on, summary, now, model))
        results = []
        for item in cleaned:
            result = self._save_item(conn, user, cur.lastrowid, item, now)
            results.append(result)
        self.db._commit()
        for result, item in zip(results, cleaned):
            decisions.record(
                self.db, "merged" if result["status"] == "duplicate" else "saved",
                source=source, via="connector", model_provider=source, model_name=model,
                details={"update_id": cur.lastrowid, "item_id": result["item_id"], "status": result["status"],
                         "observed_on": observed_on, "speaker": item["speaker"], "type": item["type"],
                         "certainty": item["certainty"], "area": item["area"], "level": item["level"],
                         "corrects": item["corrects"]})
        return {"update_id": cur.lastrowid, "source": SOURCES[source], "model": model, "date": observed_on,
                "summary": summary, "items": results,
                "message": "Saved the concise update. Nothing scheduled or confirmed was changed."}

    @staticmethod
    def _clean_item(item):
        if not isinstance(item, dict):
            raise Invalid("Each item should be an object with text, speaker, type, certainty, area and level.")
        text = clean_text(item.get("text"))
        speaker = _choice(item.get("speaker"), SPEAKERS, "speaker")
        item_type = _choice(item.get("type"), TYPES, "type")
        certainty = _choice(item.get("certainty") or "sure", CERTAINTIES, "certainty")
        area = _one_line(item.get("area") or "general", "area", 120).lower()
        if area != "general" and area not in ("trainer", "kitchen") and not area.startswith("project:"):
            raise Invalid("area should be trainer, kitchen, general, or project:<name>.")
        level = clean_level(item.get("level") or "standard")
        expires = _day(item.get("expires"), "expires", required=False)
        corrects = item.get("corrects")
        if corrects in (None, "", 0):
            corrects = None
        else:
            try:
                corrects = int(corrects)
            except (TypeError, ValueError):
                raise Invalid("corrects should be the item_id of the earlier item this one corrects.") from None
        if item_type in TEMPORARY and not expires:
            raise Invalid(f"{item_type} items need an expires date.")
        if expires and item_type not in TEMPORARY:
            raise Invalid("Only plan_change and constraint items have an expires date.")
        return {"text": text, "speaker": speaker, "type": item_type, "certainty": certainty,
                "area": area, "level": level, "expires": expires, "corrects": corrects}

    def _save_item(self, conn, user, update_id, item, now):
        fingerprint = crypto.fingerprint(_same(item["text"]))
        if conn.execute("SELECT 1 FROM dieter_chat_update_items WHERE user_id = ? AND text_hash = ? "
                        "AND status = 'deleted'", (user, fingerprint)).fetchone():
            # He deleted this before: keep nothing, so a later chat can't bring it back (Studio #207).
            return {"item_id": None, "status": "deleted_before", "conflict_note_id": None,
                    "text": "(deleted before: not saved again)"}
        duplicate = conn.execute(
            "SELECT id FROM dieter_chat_update_items WHERE user_id = ? AND text_hash = ? "
            "AND status NOT IN ('deleted', 'superseded')",
            (user, fingerprint)).fetchone()
        if not duplicate:
            duplicate = conn.execute(
                "SELECT id FROM dieter_memory WHERE user_id = ? AND text_hash = ? AND deleted = 0",
                (user, fingerprint)).fetchone()
        conflict = None if duplicate or item["corrects"] else self._conflict(conn, user, item["text"])
        status = "duplicate" if duplicate else "saved"
        if not duplicate:
            status = "conflict" if conflict else ("suggested" if item["speaker"] == "assistant" else
                                                   "check" if item["certainty"] == "unsure" else "saved")
        stored, secret = ("", crypto.encrypt(item["text"])) if item["level"] == "restricted" else (item["text"], "")
        cur = conn.execute(
            "INSERT INTO dieter_chat_update_items (update_id, user_id, text, secret_text, text_hash, speaker, "
            "item_type, expires_on, certainty, area, level, status, conflict_note_id, created_at, corrects_item_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (update_id, user, stored, secret, fingerprint, item["speaker"], item["type"], item["expires"],
             item["certainty"], item["area"], item["level"], status, conflict, now, item["corrects"]))
        if item["corrects"] and not duplicate:
            conn.execute("UPDATE dieter_chat_update_items SET status = 'superseded' WHERE id = ? AND user_id = ?",
                         (item["corrects"], user))
        return {"item_id": cur.lastrowid, "status": status, "conflict_note_id": conflict,
                "text": "(restricted: saved encrypted)" if item["level"] == "restricted" else item["text"]}

    @staticmethod
    def _conflict(conn, user, text):
        rows = conn.execute("SELECT id, text FROM dieter_memory WHERE user_id = ? AND deleted = 0 "
                            "AND needs_review = 0 AND text != ''", (user,)).fetchall()
        return next((row["id"] for row in rows if _opposes(text, row["text"])), None)

    # Reading back and deleting (Studio #207) ----------------------------------------------------------------

    def items(self, area="", query="", source="", include_expired=False, limit=20, today=None):
        """What the other assistants were told, newest first. Standard items only: private and restricted items
        never come back through the connector. Superseded, duplicate and deleted items are left out; expired
        temporary items too unless asked for."""
        user = self._user()
        conn = self._conn()
        limit = max(1, min(int(limit or 20), 50))
        today = today or date.today().isoformat()
        sql = ("SELECT i.*, u.source, u.observed_on, u.summary, u.model FROM dieter_chat_update_items i "
               "JOIN dieter_chat_updates u ON u.id = i.update_id WHERE i.user_id = ? AND i.status IN (%s)"
               % ",".join("?" * len(READABLE)))
        args = [user, *READABLE]
        area = " ".join(str(area or "").split()).lower()
        if area:
            sql += " AND i.area = ?"
            args.append(area)
        source = str(source or "").strip().lower()
        if source:
            sql += " AND u.source = ?"
            args.append(_choice(source, SOURCES, "source"))
        rows = conn.execute(sql + " ORDER BY u.observed_on DESC, i.id DESC", args).fetchall()
        words = _same(str(query or "")).split()
        out, held_back = [], 0
        for row in rows:
            if row["level"] != "standard":
                held_back += 1
                continue
            if row["expires_on"] and row["expires_on"] < today and not include_expired:
                continue
            if words and not all(w in _same(row["text"]) for w in words):
                continue
            out.append({"item_id": row["id"], "text": row["text"],
                        "said_by": "Curtis" if row["speaker"] == "user" else "assistant (a suggestion, not his)",
                        "type": row["item_type"], "status": row["status"], "certainty": row["certainty"],
                        "area": row["area"], "expires": row["expires_on"] or None,
                        "expired": bool(row["expires_on"] and row["expires_on"] < today),
                        "corrects_item_id": row["corrects_item_id"], "conflict_note_id": row["conflict_note_id"],
                        "from": SOURCES.get(row["source"], row["source"]), "model": row["model"] or None,
                        "date": row["observed_on"], "update_id": row["update_id"]})
            if len(out) >= limit:
                break
        return {"items": out, "not_shown_private_or_restricted": held_back}

    def forget(self, item_id):
        """Delete one item: its words go, a fingerprint stays so the same words aren't saved again."""
        user = self._user()
        conn = self._conn()
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            raise Invalid("item_id should be a number from chat_update_list.") from None
        row = conn.execute("SELECT i.id AS id, i.update_id AS update_id, u.source AS source FROM dieter_chat_update_items i "
                           "JOIN dieter_chat_updates u ON u.id = i.update_id "
                           "WHERE i.id = ? AND i.user_id = ? AND i.status != 'deleted'", (item_id, user)).fetchone()
        if not row:
            raise Invalid(f"There's no update item {item_id}.")
        conn.execute("UPDATE dieter_chat_update_items SET status = 'deleted', text = '', secret_text = '' "
                     "WHERE id = ? AND user_id = ?", (item_id, user))
        self.db._commit()
        decisions.record(self.db, "deleted", source=row["source"], via="connector",
                         details={"update_id": row["update_id"], "item_id": item_id})
        return {"item_id": item_id, "deleted": True}
