"""The memory store: short notes Dieter keeps about the person it's talking to (docs/dieter_memory_plan.md).

A note is one line, one fact: `about` him, something `ongoing`, or a shared `moment`. Notes are saved straight away
(no OK step); he sees, edits and deletes them on /memory. A deleted note is kept as a row (deleted = 1) so the
after-conversation pass (step 2) won't learn it again; it never reaches a chat.

Everything is scoped to the signed-in user (get_current_user_id): a chat, the page and the connector only ever see
that person's notes. Additive table only.
"""

import re
import time

from database import get_current_user_id

KINDS = {"about": "About you", "ongoing": "Ongoing", "moment": "Things we did"}
SOURCES = {"you": "you", "chat": "Ask Dieter", "chatgpt": "ChatGPT", "claude": "Claude"}
MAX_TEXT = 300
MAX_NOTES = 500  # per person; the oldest moments make room past this
CONTEXT_CHARS = 6000  # about 1,500 tokens

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'about',
    text TEXT NOT NULL,
    source TEXT DEFAULT '',
    conversation_ids TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL,
    last_used_at REAL,
    deleted INTEGER DEFAULT 0,
    deleted_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_memory_user ON dieter_memory (user_id, deleted);
"""

# Things that must never be kept, even when asked: card or account numbers, passwords, keys.
_SECRET = [
    re.compile(r"(?:\d[ -]?){12,19}"),
    re.compile(r"\b(password|passcode|passwd|pin code|api key|secret key|access token|ssn|social security)\b", re.I),
    re.compile(r"\b(sk|pk|ghp|xox[bp])[-_][A-Za-z0-9]{12,}"),
]


class Invalid(Exception):
    """Something he or an assistant can fix; the message says what."""


def clean_text(text):
    text = " ".join(str(text or "").split())
    if not text:
        raise Invalid("The note is empty.")
    if len(text) > MAX_TEXT:
        raise Invalid(f"Keep a note to one short line (under {MAX_TEXT} characters).")
    if any(p.search(text) for p in _SECRET):
        raise Invalid("Dieter doesn't keep passwords, keys or card and account numbers in its memory.")
    return text


def clean_kind(kind):
    kind = str(kind or "about").strip().lower()
    if kind not in KINDS:
        raise Invalid("kind should be about, ongoing or moment.")
    return kind


def _same(text):
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _words(query):
    return [w for w in re.findall(r"[a-z0-9']+", str(query or "").lower()) if len(w) > 2][:8]


class MemoryStore:
    def __init__(self, db):
        self.db = db
        conn = db.connect()
        conn.executescript(SCHEMA)
        conn.commit()

    def _user(self):
        user_id = get_current_user_id()
        if not user_id:
            raise Invalid("Sign in first: Dieter's memory belongs to one person.")
        return user_id

    @staticmethod
    def _row(row):
        note = dict(row)
        note["kind_label"] = KINDS.get(note["kind"], note["kind"])
        note["source_label"] = SOURCES.get(note["source"], note["source"] or "Dieter")
        when = time.localtime(note["updated_at"] or note["created_at"] or 0)
        note["day"] = f"{time.strftime('%b', when)} {when.tm_mday}, {when.tm_year}"
        return note

    def notes(self, kind=None):
        """His notes (not deleted): about him, then ongoing, then moments; newest first within each."""
        sql = "SELECT * FROM dieter_memory WHERE user_id = ? AND deleted = 0"
        args = [self._user()]
        if kind:
            sql += " AND kind = ?"
            args.append(clean_kind(kind))
        rows = self.db.connect().execute(sql + " ORDER BY updated_at DESC, id DESC", args).fetchall()
        order = list(KINDS)
        return sorted((self._row(r) for r in rows), key=lambda n: order.index(n["kind"]) if n["kind"] in order else 9)

    def note(self, note_id):
        row = self.db.connect().execute("SELECT * FROM dieter_memory WHERE id = ? AND user_id = ? AND deleted = 0",
                                        (_id(note_id), self._user())).fetchone()
        if not row:
            raise Invalid("That note isn't in Dieter's memory.")
        return self._row(row)

    def remember(self, text, kind="about", source="chat"):
        """Save a note. The same note again (ignoring case and punctuation) is refreshed, not duplicated."""
        text, kind, user = clean_text(text), clean_kind(kind), self._user()
        source = source if source in SOURCES else "chat"
        now = time.time()
        conn = self.db.connect()
        for row in conn.execute("SELECT id, text FROM dieter_memory WHERE user_id = ? AND deleted = 0", (user,)):
            if _same(row["text"]) == _same(text):
                conn.execute("UPDATE dieter_memory SET updated_at = ?, kind = ? WHERE id = ?", (now, kind, row["id"]))
                conn.commit()
                return dict(self.note(row["id"]), already=True)
        cur = conn.execute("INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (user, kind, text, source, now, now))
        conn.commit()
        self._trim(conn, user)
        return self.note(cur.lastrowid)

    def edit(self, note_id, text, kind=None):
        note = self.note(note_id)
        conn = self.db.connect()
        conn.execute("UPDATE dieter_memory SET text = ?, kind = ?, updated_at = ? WHERE id = ?",
                     (clean_text(text), clean_kind(kind or note["kind"]), time.time(), note["id"]))
        conn.commit()
        return self.note(note["id"])

    def forget(self, note_id):
        """Delete a note. The row stays (deleted) so the same thing isn't learned again; no chat ever sees it."""
        note = self.note(note_id)
        conn = self.db.connect()
        conn.execute("UPDATE dieter_memory SET deleted = 1, deleted_at = ? WHERE id = ?", (time.time(), note["id"]))
        conn.commit()
        return note

    def search(self, query, limit=10):
        """Notes matching any of the words, best match first."""
        words = _words(query)
        if not words:
            raise Invalid("Say what to look for.")
        scored = []
        for note in self.notes():
            text = note["text"].lower()
            hits = sum(1 for w in words if w in text)
            if hits:
                scored.append((hits, note["updated_at"] or 0, note))
        found = [n for _, _, n in sorted(scored, key=lambda s: (-s[0], -s[1]))[:max(1, min(int(limit), 50))]]
        if found:
            conn = self.db.connect()
            conn.executemany("UPDATE dieter_memory SET last_used_at = ? WHERE id = ?",
                             [(time.time(), n["id"]) for n in found])
            conn.commit()
        return found

    def context(self, max_chars=CONTEXT_CHARS):
        """The notes as a block for a chat's context, or "" when there are none. Never raises."""
        try:
            notes = self.notes()
        except Exception as exc:  # memory must never break a chat
            print(f"Warning: Dieter's memory unavailable: {exc!r}")
            return ""
        if not notes:
            return ""
        lines, used = [], 0
        for note in notes:
            line = f"- ({note['kind']}, {note['day']}) {note['text']}"
            if used + len(line) > max_chars:
                lines.append("- (more in memory_search)")
                break
            lines.append(line)
            used += len(line) + 1
        return "What you remember about them (their own notes, from earlier conversations):\n" + "\n".join(lines)

    def _trim(self, conn, user):
        """Past MAX_NOTES, the oldest moments are deleted to make room."""
        count = conn.execute("SELECT COUNT(*) FROM dieter_memory WHERE user_id = ? AND deleted = 0",
                             (user,)).fetchone()[0]
        if count > MAX_NOTES:
            conn.execute("UPDATE dieter_memory SET deleted = 1, deleted_at = ? WHERE id IN (SELECT id FROM "
                         "dieter_memory WHERE user_id = ? AND deleted = 0 AND kind = 'moment' ORDER BY updated_at "
                         "LIMIT ?)", (time.time(), user, count - MAX_NOTES))
            conn.commit()


def _id(value):
    try:
        return int(str(value).strip().lstrip("#"))
    except (TypeError, ValueError):
        raise Invalid("note_id should be a number.") from None
