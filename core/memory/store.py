"""The memory store: short notes Dieter keeps about the person it's talking to (docs/dieter_memory_plan.md).

A note is one line, one fact: `about` him, something `ongoing`, or a shared `moment`. Notes are saved straight away
(no OK step); he sees, edits and deletes them on /memory.

Everything is scoped to the signed-in user (get_current_user_id): a chat, the page and the connector only ever see
that person's notes. Additive tables and columns only.

Levels (Studio #54), enforced here, on the server, never by what a model asks for:
- standard: in every chat's context, and in the assistants' tools.
- private: never put into a chat by itself; found only by a search when it's relevant (memory_search).
- restricted: encrypted (crypto.py). No chat or assistant sees it, not even by searching, unless he unlocked
  restricted memories himself (a button in Ask Dieter: unlock(), a short-lived grant only his signed-in browser
  holds). Never through the ChatGPT/Claude connector. The Memory page shows it to him.
What a caller may see comes from two context variables set by the site, not by a model: VIA ("page" only on his
Memory page) and UNLOCKED. Every read of a private or restricted note by a chat or assistant goes in an access log,
without its text.

A deleted note leaves a tombstone: no text, just a keyed fingerprint of its words (and an import's external_id), so
it isn't learned or imported again.

Imported notes (a curated ChatGPT export, Studio #53) keep where they came from apart from Dieter's own conversation
ids: external_id, import_source, observed_on (when it was true) and historical (true then, maybe not now). An
uncertain one waits for his check (needs_review) and isn't used until he keeps it. The export file is never stored.
"""

import contextvars
import hashlib
import json
import re
import secrets
import time

from database import get_current_user_id

from . import crypto
from . import decisions

KINDS = {"about": "About you", "ongoing": "Ongoing", "moment": "Things we did"}
LEVELS = {"standard": "Standard", "private": "Private", "restricted": "Restricted"}
SOURCES = {"you": "you", "chat": "Ask Dieter", "chatgpt": "ChatGPT", "claude": "Claude", "duet": "Claude Duet",
           "gemini": "Antigravity (Gemini)",
           "import": "ChatGPT (imported)", "learned": "Dieter (learned from a chat)"}


def import_label(import_source):
    """Which assistant an imported note came from, from the export's own source line (Studio #207). Exports
    with no source line are ChatGPT's, as before."""
    words = str(import_source or "").lower()
    who = "Claude Duet" if "duet" in words else "Claude" if "claude" in words else "ChatGPT"
    return f"{who} (imported)"
MAX_TEXT = 300
MAX_NOTES = 500  # per person; the oldest standard moments make room past this
CONTEXT_CHARS = 6000  # about 1,500 tokens
UNLOCK_MINUTES = 30
MAX_IMPORT_BYTES = 1024 * 1024
MAX_IMPORT_NOTES = 400

# Set by the site for one request; nothing a model sends can change them.
VIA = contextvars.ContextVar("memory_via", default="assistant")  # "page" on his Memory page, "pass" for learn.py
UNLOCKED = contextvars.ContextVar("memory_unlocked", default=False)  # he unlocked restricted notes for this chat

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
CREATE TABLE IF NOT EXISTS dieter_memory_unlocks (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL,
    expires_at REAL
);
CREATE TABLE IF NOT EXISTS dieter_memory_access (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    note_id INTEGER,
    level TEXT DEFAULT '',
    via TEXT DEFAULT '',
    action TEXT DEFAULT '',
    at REAL
);
CREATE INDEX IF NOT EXISTS dieter_memory_access_user ON dieter_memory_access (user_id, at);
"""
# Added after the table first went live: (column, definition), added when missing.
COLUMNS = [("external_id", "TEXT DEFAULT ''"), ("import_source", "TEXT DEFAULT ''"), ("observed_on", "TEXT DEFAULT ''"),
           ("historical", "INTEGER DEFAULT 0"), ("needs_review", "INTEGER DEFAULT 0"), ("level", "TEXT DEFAULT 'standard'"),
           ("secret_text", "TEXT DEFAULT ''"), ("text_hash", "TEXT DEFAULT ''")]

# Things that must never be kept, even when asked: card or account numbers, passwords, keys.
_SECRET = [
    re.compile(r"(?:\d[ -]?){12,19}"),
    re.compile(r"\b(password|passcode|passwd|pin code|api key|secret key|access token|ssn|social security)\b", re.I),
    re.compile(r"\b(sk|pk|ghp|xox[bp])[-_][A-Za-z0-9]{12,}"),
    re.compile(r"\b(door|gate|lock|alarm|garage|safe|wi-?fi|pin|security|access|entry)\s*code\b", re.I),
]
# Words that suggest a note is sensitive: an import makes such a note restricted unless the export says otherwise.
_SENSITIVE = re.compile(
    r"\b(diagnos\w*|medication\w*|medicine|prescri\w*|therap\w*|counsel\w*|psychiatr\w*|depress\w*|anxiety|"
    r"adhd|autis\w*|illness|disease|cancer|surgery|pregnan\w*|allerg\w*|disabilit\w*|salary|income|debt\w*|"
    r"loan\w*|credit score|net worth|bankrupt\w*|lawsuit|divorce|religio\w*|church|mosque|synagogue|politic\w*|"
    r"union member\w*|sexual\w*|orientation|gay|lesbian|bisexual|transgender|immigra\w*|visa status|arrest\w*)\b",
    re.I)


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


def clean_level(level):
    level = str(level or "standard").strip().lower()
    if level not in LEVELS:
        raise Invalid("level should be standard, private or restricted.")
    if level == "restricted" and not crypto.available():
        raise Invalid("Restricted notes need Dieter's memory key, which isn't set up yet, so nothing was saved.")
    return level


def looks_sensitive(text):
    return bool(_SENSITIVE.search(text or ""))


def _same(text):
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _words(query):
    return [w for w in re.findall(r"[a-z0-9']+", str(query or "").lower()) if len(w) > 2][:8]


def _hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def on_page():
    return VIA.get() == "page"


def visible_levels(searching=False):
    """Which levels the current caller may see. Only the site sets VIA and UNLOCKED."""
    if on_page():
        return ("standard", "private", "restricted")
    levels = ["standard"]
    if searching:
        levels.append("private")
    if UNLOCKED.get():
        levels.append("restricted")
    return tuple(levels)


class MemoryStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        """The connection, with the tables made on first use. Not at start-up: on the live site the real database
        is restored from Cloud Storage after the code loads, over whatever was made before (Studio #57)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_memory)")}
            for column, definition in COLUMNS:
                if column not in have:
                    conn.execute(f"ALTER TABLE dieter_memory ADD COLUMN {column} {definition}")
            conn.execute("CREATE INDEX IF NOT EXISTS dieter_memory_external ON dieter_memory (user_id, external_id)")
            # Notes deleted before tombstones existed: keep only a fingerprint of their words.
            for row in conn.execute("SELECT id, text FROM dieter_memory WHERE deleted = 1 AND text != ''").fetchall():
                conn.execute("UPDATE dieter_memory SET text = '', secret_text = '', text_hash = ? WHERE id = ?",
                             (crypto.fingerprint(_same(row["text"])), row["id"]))
            self.db._commit()
            self._ready = True
        return conn

    def _user(self):
        user_id = get_current_user_id()
        if not user_id:
            raise Invalid("Sign in first: Dieter's memory belongs to one person.")
        return user_id

    # Reading -----------------------------------------------------------------------------------------------------

    @staticmethod
    def _row(row):
        note = dict(row)
        note.pop("secret_text", None)
        note.pop("text_hash", None)
        note["level"] = note.get("level") or "standard"
        if note["level"] == "restricted":
            text = crypto.decrypt(row["secret_text"])
            note["locked"] = text is None
            note["text"] = text if text is not None else "(locked: Dieter's memory key isn't available here)"
        note["kind_label"] = KINDS.get(note["kind"], note["kind"])
        note["level_label"] = LEVELS[note["level"]] if note["level"] in LEVELS else note["level"]
        note["source_label"] = SOURCES.get(note["source"], note["source"] or "Dieter")
        if note["source"] == "import":
            note["source_label"] = import_label(note.get("import_source"))
        when = time.localtime(note["updated_at"] or note["created_at"] or 0)
        note["day"] = f"{time.strftime('%b', when)} {when.tm_mday}, {when.tm_year}"
        note["as_of"] = _as_of(note.get("observed_on"))
        return note

    def _select(self, levels, to_check=False, kind=None, note_id=None):
        sql = (f"SELECT * FROM dieter_memory WHERE user_id = ? AND deleted = 0 AND needs_review = ? "
               f"AND COALESCE(NULLIF(level, ''), 'standard') IN ({', '.join('?' for _ in levels)})")
        args = [self._user(), 1 if to_check else 0, *levels]
        if kind:
            sql += " AND kind = ?"
            args.append(clean_kind(kind))
        if note_id is not None:
            sql += " AND id = ?"
            args.append(_id(note_id))
        return self._conn().execute(sql + " ORDER BY updated_at DESC, id DESC", args).fetchall()

    def notes(self, kind=None, to_check=False, searching=False):
        """His notes this caller may see: about him, then ongoing, then moments; newest first within each.
        Imported notes waiting for his check only with to_check (and only on his page)."""
        if to_check and not on_page():
            return []
        rows = self._select(visible_levels(searching), to_check=to_check, kind=kind)
        order = list(KINDS)
        notes = sorted((self._row(r) for r in rows), key=lambda n: order.index(n["kind"]) if n["kind"] in order else 9)
        self._log_reads(notes, "list")
        self._log_decisions(notes, "retrieved", {"method": "list"})
        return notes

    def note(self, note_id, to_check=False):
        """One of his notes, if this caller may see it."""
        rows = self._select(visible_levels(searching=True), note_id=note_id)
        if not rows and to_check and on_page():
            rows = self._select(visible_levels(), to_check=True, note_id=note_id)
        if not rows:
            raise Invalid("That note isn't in Dieter's memory.")
        return self._row(rows[0])

    def search(self, query, limit=10):
        """Notes matching any of the words, best match first. Private notes can be found this way."""
        words = _words(query)
        if not words:
            raise Invalid("Say what to look for.")
        scored = []
        for row in self._select(visible_levels(searching=True)):
            note = self._row(row)
            if note.get("locked"):
                continue
            text = note["text"].lower()
            hits = sum(1 for w in words if w in text)
            if hits:
                scored.append((hits, note["updated_at"] or 0, note))
        found = [n for _, _, n in sorted(scored, key=lambda s: (-s[0], -s[1]))[:max(1, min(int(limit), 50))]]
        if found:
            conn = self._conn()
            conn.executemany("UPDATE dieter_memory SET last_used_at = ? WHERE id = ?",
                             [(time.time(), n["id"]) for n in found])
            self.db._commit()
        self._log_reads(found, "search")
        self._log_decisions(found, "retrieved", {"method": "search", "query_terms": len(words)})
        return found

    def context(self, max_chars=CONTEXT_CHARS):
        """The notes for a chat's context, or "" when there are none. Never raises. Standard notes only, plus
        restricted ones while he has them unlocked; private notes come only from a search."""
        try:
            notes = self.notes()
        except Exception as exc:  # memory must never break a chat
            print(f"Warning: Dieter's memory unavailable: {exc!r}")
            return ""
        notes = [n for n in notes if not n.get("locked")]
        if not notes:
            return ""
        lines, used = [], 0
        for note in notes:
            when = f"as of {note['as_of']}" if note["as_of"] else note["day"]
            then = ", true then, may have changed" if note["historical"] else ""
            tag = ", restricted: he unlocked it for this chat; don't repeat it unless it matters" \
                if note["level"] == "restricted" else ""
            line = f"- ({note['kind']}, {when}{then}{tag}) {note['text']}"
            if used + len(line) > max_chars:
                lines.append("- (more in memory_search)")
                break
            lines.append(line)
            used += len(line) + 1
        return "What you remember about them (their own notes, from earlier conversations):\n" + "\n".join(lines)

    def counts(self):
        """How many notes of each level he has (for Ask Dieter's unlock button; no text)."""
        rows = self._conn().execute(
            "SELECT COALESCE(NULLIF(level, ''), 'standard') AS level, COUNT(*) AS n FROM dieter_memory "
            "WHERE user_id = ? AND deleted = 0 AND needs_review = 0 GROUP BY 1", (self._user(),)).fetchall()
        return {r["level"]: r["n"] for r in rows}

    # Writing -----------------------------------------------------------------------------------------------------

    def _matches(self, conn, user, text, deleted=False):
        """The row (if any) with the same words; deleted=True looks at tombstones too."""
        prints = sorted(crypto.fingerprints(_same(text)))
        sql = f"SELECT id, deleted FROM dieter_memory WHERE user_id = ? AND text_hash IN ({', '.join('?' for _ in prints)})"
        if not deleted:
            sql += " AND deleted = 0"
        return conn.execute(sql + " ORDER BY deleted", (user, *prints)).fetchone()

    def _stored(self, text, level):
        """(text column, secret_text column, text_hash) for a note at this level."""
        fingerprint = crypto.fingerprint(_same(text))
        if level == "restricted":
            return "", crypto.encrypt(text), fingerprint
        return text, "", fingerprint

    def remember(self, text, kind="about", source="chat", level="standard"):
        """Save a note. The same note again (ignoring case and punctuation) is refreshed, not duplicated."""
        text, kind, level, user = clean_text(text), clean_kind(kind), clean_level(level), self._user()
        source = source if source in SOURCES else "chat"
        now = time.time()
        conn = self._conn()
        same = self._matches(conn, user, text)
        if same:
            # Asked to remember something waiting for his check: that's his OK. A level only ever goes up here.
            row = conn.execute("SELECT level FROM dieter_memory WHERE id = ?", (same["id"],)).fetchone()
            order = list(LEVELS)
            keep = max(level, row["level"] or "standard", key=order.index)
            stored, secret, fingerprint = self._stored(text, keep)
            conn.execute("UPDATE dieter_memory SET updated_at = ?, kind = ?, needs_review = 0, level = ?, text = ?, "
                         "secret_text = ?, text_hash = ? WHERE id = ?",
                         (now, kind, keep, stored, secret, fingerprint, same["id"]))
            self.db._commit()
            decisions.record(self.db, "merged", same["id"], source, VIA.get(), {"kind": kind, "level": keep})
            return dict(self._row(conn.execute("SELECT * FROM dieter_memory WHERE id = ?", (same["id"],)).fetchone()),
                        already=True)
        stored, secret, fingerprint = self._stored(text, level)
        cur = conn.execute("INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at, level, "
                           "secret_text, text_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (user, kind, stored, source, now, now, level, secret, fingerprint))
        self.db._commit()
        decisions.record(self.db, "saved", cur.lastrowid, source, VIA.get(), {"kind": kind, "level": level})
        self._trim(conn, user)
        return self._row(conn.execute("SELECT * FROM dieter_memory WHERE id = ?", (cur.lastrowid,)).fetchone())

    def learn(self, text, kind, level):
        """A note the memory pass (learn.py) picked up. False when he already has it, or deleted it before."""
        text, kind, level, user = clean_text(text), clean_kind(kind), clean_level(level), self._user()
        conn = self._conn()
        if self._matches(conn, user, text, deleted=True):
            return False
        stored, secret, fingerprint = self._stored(text, level)
        now = time.time()
        cur = conn.execute("INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at, level, "
                     "secret_text, text_hash) VALUES (?, ?, ?, 'learned', ?, ?, ?, ?, ?)",
                     (user, kind, stored, now, now, level, secret, fingerprint))
        self.db._commit()
        decisions.record(self.db, "saved", cur.lastrowid, "learned", VIA.get(), {"kind": kind, "level": level})
        self._trim(conn, user)
        return True

    def revise(self, note_id, text, at_least=None):
        """The memory pass brings a note up to date. Its level never goes down."""
        note = self.note(note_id)
        corrected_decision = decisions.latest_change(self.db, note["id"])
        if note.get("locked"):
            raise Invalid("That note is locked here.")
        order = list(LEVELS)
        level = max(note["level"], at_least or "standard", key=order.index)
        text, level = clean_text(text), clean_level(level)
        stored, secret, fingerprint = self._stored(text, level)
        conn = self._conn()
        conn.execute("UPDATE dieter_memory SET text = ?, secret_text = ?, text_hash = ?, level = ?, updated_at = ? "
                     "WHERE id = ?", (stored, secret, fingerprint, level, time.time(), note["id"]))
        self.db._commit()
        decisions.record(self.db, "replaced", note["id"], note.get("source"), VIA.get(),
                         {"kind": note["kind"], "level": level}, corrects_decision_id=corrected_decision)
        return self.note(note["id"])

    def edit(self, note_id, text, kind=None, keep=False, level=None):
        """Change a note (his page). keep=True also confirms an imported note that was waiting for his check."""
        if not on_page():
            raise Invalid("Notes are changed on the Memory page.")
        note = self.note(note_id, to_check=True)
        corrected_decision = decisions.latest_change(self.db, note["id"])
        if note.get("locked"):
            raise Invalid("That note is locked here: Dieter's memory key isn't available.")
        text, level = clean_text(text), clean_level(level or note["level"])
        stored, secret, fingerprint = self._stored(text, level)
        conn = self._conn()
        conn.execute("UPDATE dieter_memory SET text = ?, secret_text = ?, text_hash = ?, kind = ?, level = ?, "
                     "updated_at = ?, needs_review = ? WHERE id = ?",
                     (stored, secret, fingerprint, clean_kind(kind or note["kind"]), level, time.time(),
                      0 if keep else note["needs_review"], note["id"]))
        self.db._commit()
        decisions.record(self.db, "corrected", note["id"], "you", VIA.get(),
                         {"kind": clean_kind(kind or note["kind"]), "level": level, "confirmed": bool(keep)},
                         corrects_decision_id=corrected_decision)
        return self.note(note["id"], to_check=True)

    def keep(self, note_id):
        """He checked an imported note: it's used from now on (at its level)."""
        note = self.note(note_id, to_check=True)
        conn = self._conn()
        conn.execute("UPDATE dieter_memory SET needs_review = 0, updated_at = ? WHERE id = ?", (time.time(), note["id"]))
        self.db._commit()
        decisions.record(self.db, "confirmed", note["id"], "you", VIA.get(),
                         {"kind": note["kind"], "level": note["level"]})
        return self.note(note["id"])

    def forget(self, note_id, to_check=False):
        """Delete a note: its text goes; a fingerprint of its words stays so it isn't learned or imported again."""
        note = self.note(note_id, to_check=to_check)
        conn = self._conn()
        row = conn.execute("SELECT text, secret_text, text_hash FROM dieter_memory WHERE id = ?", (note["id"],)).fetchone()
        fingerprint = row["text_hash"] or crypto.fingerprint(_same(row["text"] or note["text"]))
        conn.execute("UPDATE dieter_memory SET deleted = 1, deleted_at = ?, text = '', secret_text = '', "
                     "text_hash = ? WHERE id = ?", (time.time(), fingerprint, note["id"]))
        self.db._commit()
        decisions.record(self.db, "deleted", note["id"], "you" if on_page() else note.get("source"), VIA.get(),
                         {"kind": note["kind"], "level": note["level"]})
        return {k: note[k] for k in ("id", "kind", "level")}

    def _trim(self, conn, user):
        """Past MAX_NOTES, the oldest standard moments are deleted (as tombstones) to make room."""
        count = conn.execute("SELECT COUNT(*) FROM dieter_memory WHERE user_id = ? AND deleted = 0",
                             (user,)).fetchone()[0]
        if count > MAX_NOTES:
            old = conn.execute("SELECT id, text FROM dieter_memory WHERE user_id = ? AND deleted = 0 AND kind = 'moment' "
                               "AND COALESCE(NULLIF(level, ''), 'standard') = 'standard' ORDER BY updated_at LIMIT ?",
                               (user, count - MAX_NOTES)).fetchall()
            conn.executemany("UPDATE dieter_memory SET deleted = 1, deleted_at = ?, text = '', text_hash = ? "
                             "WHERE id = ?", [(time.time(), crypto.fingerprint(_same(r["text"])), r["id"]) for r in old])
            self.db._commit()

    # Unlocking restricted notes, and the access log -----------------------------------------------------------------

    def unlock(self):
        """He tapped Unlock in Ask Dieter (his signed-in browser): a grant for the next UNLOCK_MINUTES. The token
        goes back to his browser only; models never see it."""
        user = self._user()
        token = secrets.token_urlsafe(24)
        now = time.time()
        conn = self._conn()
        conn.execute("DELETE FROM dieter_memory_unlocks WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO dieter_memory_unlocks (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                     (_hash_token(token), user, now, now + UNLOCK_MINUTES * 60))
        conn.execute("INSERT INTO dieter_memory_access (user_id, level, via, action, at) VALUES (?, 'restricted', "
                     "'page', 'unlock', ?)", (user, now))
        self.db._commit()
        return {"token": token, "minutes": UNLOCK_MINUTES}

    def lock(self, token):
        conn = self._conn()
        conn.execute("DELETE FROM dieter_memory_unlocks WHERE token_hash = ? AND user_id = ?",
                     (_hash_token(str(token or "")), self._user()))
        self.db._commit()

    def is_unlocked(self, token):
        """True only for a live grant of the signed-in person."""
        if not token or not crypto.available():
            return False
        user = get_current_user_id()
        row = self._conn().execute(
            "SELECT 1 FROM dieter_memory_unlocks WHERE token_hash = ? AND user_id = ? AND expires_at > ?",
            (_hash_token(str(token)), user, time.time())).fetchone() if user else None
        return bool(row)

    def _log_reads(self, notes, action):
        """A chat or assistant read private or restricted notes: when, which, how. Never the text."""
        if on_page():
            return
        sensitive = [n for n in notes if n.get("level") in ("private", "restricted")]
        if not sensitive:
            return
        try:
            conn = self._conn()
            conn.executemany("INSERT INTO dieter_memory_access (user_id, note_id, level, via, action, at) "
                             "VALUES (?, ?, ?, ?, ?, ?)",
                             [(n["user_id"], n["id"], n["level"], VIA.get(), action, time.time()) for n in sensitive])
            self.db._commit()
        except Exception as exc:
            print(f"Warning: memory access log failed: {exc!r}")

    def _log_decisions(self, notes, action, details=None):
        """Track model/assistant retrievals. His own Memory page is inspection, not a retrieval decision."""
        if on_page() or (VIA.get() == "pass" and not decisions.MODEL_PROVIDER.get()):
            return
        for note in notes:
            decisions.record(self.db, action, note.get("id"), note.get("source"), VIA.get(), details)

    def access_log(self, limit=30):
        rows = self._conn().execute(
            "SELECT note_id, level, via, action, at FROM dieter_memory_access WHERE user_id = ? ORDER BY at DESC "
            "LIMIT ?", (self._user(), limit)).fetchall()
        out = []
        for r in rows:
            when = time.localtime(r["at"])
            out.append(dict(r, when=f"{time.strftime('%b', when)} {when.tm_mday}, {time.strftime('%H:%M', when)}"))
        return out

    # Importing a curated export (Studio #53) ---------------------------------------------------------------------
    # Two steps: preview() says what would happen, nothing saved; then import_notes() saves.

    def preview(self, records):
        """Each record with what importing would do: new, to_check, already (here already), deleted (he deleted
        it before: skipped), or problem (with why)."""
        conn, user = self._conn(), self._user()
        by_id = {r["external_id"]: r["deleted"] for r in conn.execute(
            "SELECT external_id, deleted FROM dieter_memory WHERE user_id = ? AND external_id != ''", (user,))}
        seen, out = set(), []
        for record in records:
            r = dict(record)
            if r.get("problem"):
                r["action"] = "problem"
            elif r["external_id"] in by_id:
                r["action"] = "deleted" if by_id[r["external_id"]] else "already"
            elif r["external_id"] in seen:
                r["action"] = "already"
            else:
                match = self._matches(conn, user, r["text"], deleted=True)
                if match:
                    r["action"] = "deleted" if match["deleted"] else "already"
                else:
                    r["action"] = "to_check" if r["uncertain"] else "new"
            seen.add(r.get("external_id"))
            out.append(r)
        return out

    def import_notes(self, records):
        """Save the new ones (uncertain ones wait for his check). Returns the preview."""
        planned = self.preview(records)
        user, now = self._user(), time.time()
        conn = self._conn()
        for r in planned:
            if r["action"] not in ("new", "to_check"):
                continue
            stored, secret, fingerprint = self._stored(r["text"], r["level"])
            conn.execute(
                "INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at, external_id, "
                "import_source, observed_on, historical, needs_review, level, secret_text, text_hash) "
                "VALUES (?, ?, ?, 'import', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user, r["kind"], stored, now, now, r["external_id"], r["source"], r["date"],
                 1 if r["historical"] else 0, 1 if r["action"] == "to_check" else 0, r["level"], secret, fingerprint))
        self.db._commit()
        self._trim(conn, user)
        return planned


def export_notes(store, include_restricted=False):
    """His notes as a file the import reads back (same fields as read_export). Restricted notes only when asked
    for, and only readable ones. Notes waiting for his check and forgotten notes are left out. Page use only."""
    notes = [n for n in store.notes() if include_restricted or n["level"] != "restricted"]
    out = []
    for n in sorted((n for n in notes if not n.get("locked")), key=lambda n: n["id"]):
        item = {"id": n.get("external_id") or f"dieter-{n['id']}", "text": n["text"], "kind": n["kind"],
                "level": n["level"], "source": n["source_label"]}
        if n.get("observed_on"):
            item["date"] = n["observed_on"]
        if n.get("historical"):
            item["current"] = False
        out.append(item)
    return {"format": "dieter-memory-export", "notes": out}


def read_export(data):
    """Parse an export: JSON, either a list of notes or {"notes": [...]}. Each note: id (stable), text, kind
    (about / ongoing / moment), and optionally date (YYYY-MM-DD or YYYY-MM), current (false: true then, maybe not
    now), uncertain (true: wait for his check), level (standard / private / restricted), sensitive (true: restricted),
    source. A note that looks sensitive and says no level is restricted. Returns records; a bad one carries "problem"
    instead of stopping the rest. Raises Invalid when the file itself can't be read."""
    if isinstance(data, (bytes, bytearray)):
        if len(data) > MAX_IMPORT_BYTES:
            raise Invalid("That file is over 1 MB. A memory export should be much smaller.")
        data = data.decode("utf-8-sig", errors="replace")
    try:
        parsed = json.loads(data)
    except ValueError:
        raise Invalid("That isn't a JSON file Dieter can read.") from None
    items = parsed.get("notes") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list) or not items:
        raise Invalid("No notes in that file: expected a list of notes, or {\"notes\": [...]}.")
    if len(items) > MAX_IMPORT_NOTES:
        raise Invalid(f"That's {len(items)} notes; import at most {MAX_IMPORT_NOTES} at a time.")
    records = []
    for n, item in enumerate(items, 1):
        item = item if isinstance(item, dict) else {}
        text = " ".join(str(item.get("text") or "").split())
        level = str(item.get("level") or "").strip().lower()
        if not level:
            level = "restricted" if item.get("sensitive") or looks_sensitive(text) else "standard"
        record = {"row": n, "external_id": " ".join(str(item.get("id") or item.get("external_id") or "").split())[:120],
                  "text": text, "kind": str(item.get("kind") or "about"), "level": level, "date": "",
                  "historical": item.get("current") is False or bool(item.get("historical")),
                  "uncertain": bool(item.get("uncertain")),
                  "source": " ".join(str(item.get("source") or "ChatGPT curated memory").split())[:120]}
        try:
            if not record["external_id"]:
                raise Invalid("it has no id (each note needs a stable id, so importing again adds nothing twice).")
            record["text"] = clean_text(record["text"])
            record["kind"] = clean_kind(record["kind"])
            record["level"] = clean_level(record["level"])
            record["date"] = _date(item.get("date") or item.get("observed_on"))
        except Invalid as exc:
            record["problem"] = str(exc)
        records.append(record)
    return records


def _date(value):
    value = str(value or "").strip()
    if not value:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", value):
        return value
    raise Invalid("its date should look like 2025-06-01 or 2025-06.")


def _as_of(value):
    if not value:
        return ""
    try:
        parts = [int(p) for p in value.split("-")]
        month = time.strftime("%b", time.strptime(str(parts[1]), "%m"))
        return f"{month} {parts[2]}, {parts[0]}" if len(parts) == 3 else f"{month} {parts[0]}"
    except (ValueError, IndexError):
        return value


def _id(value):
    try:
        return int(str(value).strip().lstrip("#"))
    except (TypeError, ValueError):
        raise Invalid("note_id should be a number.") from None
