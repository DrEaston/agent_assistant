"""Structured, consented summaries from conversations outside Dieter (Studio #82)."""

import re
import time
from datetime import date

from database import get_current_user_id

from . import crypto, decisions
from .store import Invalid, clean_level, clean_text

SOURCES = {"chatgpt": "ChatGPT", "claude": "Claude"}
SPEAKERS = {"user", "assistant"}
TYPES = {"goal", "decision", "preference", "plan_change", "constraint", "question"}
CERTAINTIES = {"sure", "unsure"}
TEMPORARY = {"plan_change", "constraint"}
MAX_ITEMS = 20
MAX_SUMMARY = 500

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
            self.db._commit()
            self._ready = True
        return conn

    @staticmethod
    def _user():
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first: chat updates belong to one person.")
        return user

    def submit(self, source, observed_on, summary, items):
        user = self._user()
        source = _choice(source, SOURCES, "source")
        observed_on = _day(observed_on)
        summary = _one_line(summary, "summary", MAX_SUMMARY)
        if not isinstance(items, list) or not items:
            raise Invalid("items should contain at least one meaningful update.")
        if len(items) > MAX_ITEMS:
            raise Invalid(f"Send at most {MAX_ITEMS} items in one update.")
        cleaned = [self._clean_item(item) for item in items]
        conn, now = self._conn(), time.time()
        cur = conn.execute("INSERT INTO dieter_chat_updates "
                           "(user_id, source, observed_on, summary, created_at) VALUES (?, ?, ?, ?, ?)",
                           (user, source, observed_on, summary, now))
        results = []
        for item in cleaned:
            result = self._save_item(conn, user, cur.lastrowid, item, now)
            results.append(result)
        self.db._commit()
        for result, item in zip(results, cleaned):
            decisions.record(
                self.db, "merged" if result["status"] == "duplicate" else "saved",
                source=source, via="connector", model_provider=source,
                details={"update_id": cur.lastrowid, "item_id": result["item_id"], "status": result["status"],
                         "observed_on": observed_on, "speaker": item["speaker"], "type": item["type"],
                         "certainty": item["certainty"], "area": item["area"], "level": item["level"]})
        return {"update_id": cur.lastrowid, "source": SOURCES[source], "date": observed_on,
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
        if item_type in TEMPORARY and not expires:
            raise Invalid(f"{item_type} items need an expires date.")
        if expires and item_type not in TEMPORARY:
            raise Invalid("Only plan_change and constraint items have an expires date.")
        return {"text": text, "speaker": speaker, "type": item_type, "certainty": certainty,
                "area": area, "level": level, "expires": expires}

    def _save_item(self, conn, user, update_id, item, now):
        fingerprint = crypto.fingerprint(_same(item["text"]))
        duplicate = conn.execute(
            "SELECT id FROM dieter_chat_update_items WHERE user_id = ? AND text_hash = ? AND status != 'deleted'",
            (user, fingerprint)).fetchone()
        if not duplicate:
            duplicate = conn.execute(
                "SELECT id FROM dieter_memory WHERE user_id = ? AND text_hash = ? AND deleted = 0",
                (user, fingerprint)).fetchone()
        conflict = None if duplicate else self._conflict(conn, user, item["text"])
        status = "duplicate" if duplicate else "saved"
        if not duplicate:
            status = "conflict" if conflict else ("suggested" if item["speaker"] == "assistant" else
                                                   "check" if item["certainty"] == "unsure" else "saved")
        stored, secret = ("", crypto.encrypt(item["text"])) if item["level"] == "restricted" else (item["text"], "")
        cur = conn.execute(
            "INSERT INTO dieter_chat_update_items (update_id, user_id, text, secret_text, text_hash, speaker, "
            "item_type, expires_on, certainty, area, level, status, conflict_note_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (update_id, user, stored, secret, fingerprint, item["speaker"], item["type"], item["expires"],
             item["certainty"], item["area"], item["level"], status, conflict, now))
        return {"item_id": cur.lastrowid, "status": status, "conflict_note_id": conflict,
                "text": "(restricted: saved encrypted)" if item["level"] == "restricted" else item["text"]}

    @staticmethod
    def _conflict(conn, user, text):
        rows = conn.execute("SELECT id, text FROM dieter_memory WHERE user_id = ? AND deleted = 0 "
                            "AND needs_review = 0 AND text != ''", (user,)).fetchall()
        return next((row["id"] for row in rows if _opposes(text, row["text"])), None)
