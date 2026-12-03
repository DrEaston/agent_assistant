"""The memory store: short notes Dieter keeps about the person it's talking to (docs/dieter_memory_plan.md).

A note is one line, one fact: `about` him, something `ongoing`, or a shared `moment`. Notes are saved straight away
(no OK step); he sees, edits and deletes them on /memory. A deleted note is kept as a row (deleted = 1) so the
after-conversation pass (step 2) won't learn it again; it never reaches a chat.

Everything is scoped to the signed-in user (get_current_user_id): a chat, the page and the connector only ever see
that person's notes. Additive table and columns only.

Imported notes (a curated ChatGPT export, Studio #53) keep where they came from apart from Dieter's own conversation
ids: external_id (the export's stable id, so a re-import adds nothing twice and never brings back a deleted note),
import_source, observed_on (when it was true) and historical (true then, maybe not now). An uncertain one waits for
his check (needs_review) and isn't used by any chat until he keeps it. The export itself is never stored or logged.
"""

import json
import re
import time

from database import get_current_user_id

KINDS = {"about": "About you", "ongoing": "Ongoing", "moment": "Things we did"}
SOURCES = {"you": "you", "chat": "Ask Dieter", "chatgpt": "ChatGPT", "claude": "Claude", "import": "ChatGPT (imported)"}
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
# Added after the table first went live: (column, definition), added when missing.
COLUMNS = [("external_id", "TEXT DEFAULT ''"), ("import_source", "TEXT DEFAULT ''"), ("observed_on", "TEXT DEFAULT ''"),
           ("historical", "INTEGER DEFAULT 0"), ("needs_review", "INTEGER DEFAULT 0")]
MAX_IMPORT_BYTES = 1024 * 1024
MAX_IMPORT_NOTES = 400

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
        have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_memory)")}
        for column, definition in COLUMNS:
            if column not in have:
                conn.execute(f"ALTER TABLE dieter_memory ADD COLUMN {column} {definition}")
        conn.execute("CREATE INDEX IF NOT EXISTS dieter_memory_external ON dieter_memory (user_id, external_id)")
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
        note["as_of"] = _as_of(note.get("observed_on"))
        return note

    def notes(self, kind=None, to_check=False):
        """His notes (not deleted): about him, then ongoing, then moments; newest first within each.
        Imported notes waiting for his check are left out (to_check=True lists only those)."""
        sql = "SELECT * FROM dieter_memory WHERE user_id = ? AND deleted = 0 AND needs_review = ?"
        args = [self._user(), 1 if to_check else 0]
        if kind:
            sql += " AND kind = ?"
            args.append(clean_kind(kind))
        rows = self.db.connect().execute(sql + " ORDER BY updated_at DESC, id DESC", args).fetchall()
        order = list(KINDS)
        return sorted((self._row(r) for r in rows), key=lambda n: order.index(n["kind"]) if n["kind"] in order else 9)

    def note(self, note_id, to_check=False):
        """One of his notes. One waiting for his check is only found with to_check (the Memory page)."""
        sql = "SELECT * FROM dieter_memory WHERE id = ? AND user_id = ? AND deleted = 0"
        if not to_check:
            sql += " AND needs_review = 0"
        row = self.db.connect().execute(sql, (_id(note_id), self._user())).fetchone()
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
                # Asked to remember something waiting for his check: that's his OK.
                conn.execute("UPDATE dieter_memory SET updated_at = ?, kind = ?, needs_review = 0 WHERE id = ?",
                             (now, kind, row["id"]))
                conn.commit()
                return dict(self.note(row["id"]), already=True)
        cur = conn.execute("INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (user, kind, text, source, now, now))
        conn.commit()
        self._trim(conn, user)
        return self.note(cur.lastrowid)

    def edit(self, note_id, text, kind=None, keep=False):
        """Change a note (his page). keep=True also confirms an imported note that was waiting for his check."""
        note = self.note(note_id, to_check=True)
        conn = self.db.connect()
        conn.execute("UPDATE dieter_memory SET text = ?, kind = ?, updated_at = ?, needs_review = ? WHERE id = ?",
                     (clean_text(text), clean_kind(kind or note["kind"]), time.time(),
                      0 if keep else note["needs_review"], note["id"]))
        conn.commit()
        return self.note(note["id"], to_check=True)

    def keep(self, note_id):
        """He checked an imported note: chats use it from now on."""
        note = self.note(note_id, to_check=True)
        conn = self.db.connect()
        conn.execute("UPDATE dieter_memory SET needs_review = 0, updated_at = ? WHERE id = ?", (time.time(), note["id"]))
        conn.commit()
        return self.note(note["id"])

    def forget(self, note_id, to_check=False):
        """Delete a note. The row stays (deleted) so the same thing isn't learned again; no chat ever sees it."""
        note = self.note(note_id, to_check=to_check)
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
            when = f"as of {note['as_of']}" if note["as_of"] else note["day"]
            then = ", true then, may have changed" if note["historical"] else ""
            line = f"- ({note['kind']}, {when}{then}) {note['text']}"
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


    # Importing a curated export (Studio #53). Two steps: preview() says what would happen, nothing saved; then
    # import_notes() saves. Both take the parsed records from read_export().

    def _existing(self):
        conn, user = self.db.connect(), self._user()
        by_id, texts = {}, {}
        for row in conn.execute("SELECT id, text, external_id, deleted FROM dieter_memory WHERE user_id = ?", (user,)):
            if row["external_id"]:
                by_id[row["external_id"]] = row["deleted"]
            if not row["deleted"]:
                texts[_same(row["text"])] = row["id"]
        return by_id, texts

    def preview(self, records):
        """Each record with what importing would do: new, to_check, already (here already), deleted (he deleted
        it before: skipped), or problem (with why)."""
        by_id, texts = self._existing()
        seen, out = set(), []
        for record in records:
            r = dict(record)
            if r.get("problem"):
                r["action"] = "problem"
            elif r["external_id"] in by_id:
                r["action"] = "deleted" if by_id[r["external_id"]] else "already"
            elif r["external_id"] in seen or _same(r["text"]) in texts:
                r["action"] = "already"
            else:
                r["action"] = "to_check" if r["uncertain"] else "new"
            seen.add(r.get("external_id"))
            out.append(r)
        return out

    def import_notes(self, records):
        """Save the new ones (uncertain ones wait for his check). Returns the preview with counts."""
        planned = self.preview(records)
        user, now = self._user(), time.time()
        conn = self.db.connect()
        for r in planned:
            if r["action"] not in ("new", "to_check"):
                continue
            conn.execute(
                "INSERT INTO dieter_memory (user_id, kind, text, source, created_at, updated_at, external_id, "
                "import_source, observed_on, historical, needs_review) VALUES (?, ?, ?, 'import', ?, ?, ?, ?, ?, ?, ?)",
                (user, r["kind"], r["text"], now, now, r["external_id"], r["source"], r["date"],
                 1 if r["historical"] else 0, 1 if r["action"] == "to_check" else 0))
        conn.commit()
        self._trim(conn, user)
        return planned


def read_export(data):
    """Parse an export: JSON, either a list of notes or {"notes": [...]}. Each note: id (stable), text, kind
    (about / ongoing / moment), and optionally date (YYYY-MM-DD or YYYY-MM), current (false: true then, maybe not
    now), uncertain (true: wait for his check), source. Returns records; a bad one carries "problem" instead of
    stopping the rest. Raises Invalid when the file itself can't be read."""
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
        record = {"row": n, "external_id": " ".join(str(item.get("id") or item.get("external_id") or "").split())[:120],
                  "text": " ".join(str(item.get("text") or "").split()), "kind": str(item.get("kind") or "about"),
                  "date": "", "historical": item.get("current") is False or bool(item.get("historical")),
                  "uncertain": bool(item.get("uncertain")),
                  "source": " ".join(str(item.get("source") or "ChatGPT curated memory").split())[:120]}
        try:
            if not record["external_id"]:
                raise Invalid("it has no id (each note needs a stable id, so importing again adds nothing twice).")
            record["text"] = clean_text(record["text"])
            record["kind"] = clean_kind(record["kind"])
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
