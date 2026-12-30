"""The notifications store: one list of everything waiting on him, from any app (docs/notifications_plan.md).

Two kinds of item, shown together ("For you" on Today, /notifications, the count in the dock):
- **Posted**: an app calls post() when something happens ("How are you recovering?", "Ready to merge"). Each has a
  key (e.g. "recovery:21209969558"), so the same thing is never posted twice: once he's done with it or dismissed
  it, posting the same key again does nothing. Posted items can be pushed to his phone (core/notify/push.py).
- **Live**: counts an app already keeps (reports to check, Logbook proposals, pictures waiting), read fresh each
  time by a small source function registered with add_source(). Nothing to keep in sync.

Everything is per person (user_id); a source gets the person and whether they're an admin. Additive table only.
"""

import hashlib
from datetime import datetime, timedelta, timezone
import json
import re
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    app TEXT NOT NULL,
    kind TEXT DEFAULT '',
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT DEFAULT '',
    url TEXT DEFAULT '',
    created_at REAL,
    due_at REAL,
    push INTEGER DEFAULT 0,
    pushed_at REAL,
    done_at REAL,
    dismissed_at REAL,
    minutes INTEGER,
    options TEXT DEFAULT '',
    reply_to TEXT DEFAULT '',
    answer TEXT,
    answered_at REAL,
    answer_read_at REAL,
    owner TEXT DEFAULT '',
    UNIQUE (user_id, key)
);
CREATE INDEX IF NOT EXISTS dieter_notifications_open ON dieter_notifications (user_id, done_at, dismissed_at);
"""


def complete_todo(database, notifications, user_id, item_id, done=True):
    """Complete/reopen a to-do and its notifications as one shared operation."""
    prefix = f"todo:{item_id}:"
    if done:
        database.mark_scheduler_item_complete(item_id)
        notifications.done_prefix(user_id, prefix)
    else:
        database.reopen_scheduler_item(item_id)
        notifications.reopen_prefix(user_id, prefix)

# Studio #250: system incidents that are the agents' to recover from (unanswered agent messages, a failed main test run,
# a review that's overdue, a quiet usage meter). They're kept, pushed when critical and shown on Studio's Now under
# System incidents, but they never fill his To do list or its count. An item posted with owner "curtis" is a real
# action for him even when it's one of these kinds; owner "agents" marks any other kind as the agents' own.
AGENT_OWNED_KINDS = frozenset({"coordination", "build-failure", "usage_silent"})


def agent_owned(item):
    owner = str((item or {}).get("owner") or "").strip()
    if owner:
        return owner == "agents"
    return (item or {}).get("kind") in AGENT_OWNED_KINDS


# One definition for the places that say Curtis is needed: For you, its count, immediate phone pushes, and the
# scheduled digest.  Informational notices still remain in notification history, but do not interrupt him or make
# an agent-owned wait look like his task.  Unknown/legacy notices remain actionable so an older genuine request is
# never silently hidden.
INFORMATIONAL_KINDS = frozenset({"meal-plan", "usage_warning", "coordination", "build-failure", "product-update"})
HUMAN_ONLY_KINDS = frozenset({"approval", "question", "project-action", "recovery", "todo", "review", "merge", "note",
                              "reminder"})


def optional_learning(task):
    """Keep self-paced lessons in Academy. An explicit reminder or commitment still uses the scheduler."""
    title = task.get("title") or ""
    notes = task.get("notes") or ""
    if (task.get("starts_at") or task.get("ends_at")
            or re.search(r"\b(required|mandatory|deadline|due by|remind me|appointment|urgent)\b",
                         f"{title} {notes}", re.I)):
        return False
    # Legacy self-paced tutorials link to their project notes, sometimes before a chapter is published.
    return (task.get("source") == "academy"
            or bool(re.search(r"\b(?:tutorial|lesson|course|module|quest)\b", title, re.I)
                    and (str(task.get("url") or "").startswith("/academy/")
                         or re.search(r"\b(?:academy|self[- ]paced|optional)\b", f"{title} {notes}", re.I))))


def generic_handoff(text):
    return bool(re.fullmatch(r"(?:(?:claude|codex|chatgpt)['\u2019]s reply is in|open this project for your next step)[.!]?",
                             str(text or "").strip(), re.I))


def update_history(item):
    """Recognize routine results, retaining decisions, alerts and actionable exceptions."""
    if item.get("kind") not in ("note", "research-update", "build-complete", "project-action", ""):
        return ""
    title = item.get("title") or ""
    text = f"{title} {item.get('body') or ''}"
    if (item.get("owner") == "curtis" or item.get("option_list") or item.get("options") not in (None, "", "[]")
            or re.search(r"\?|\b(urgent|critical|security|incident|failed|failure|outage|blocked|approval|approve|"
                         r"review|choose|decide|decision|please|action required|needs? you)\b", text, re.I)):
        return ""
    if item.get("kind") == "research-update" or re.search(
            r"(?:^|: )(?:research update|research (?:run|job)|lab run|experiment) (?:finished|complete[d]?)\b"
            r"|(?:^|: )research update:", title, re.I):
        url = clean_url(item.get("url"))
        return url if url.startswith(("/projects/", "/lab/")) else "/lab"
    if item.get("kind") == "build-complete" or re.search(
            r"(?:^|: )(?:build|deploy|deployment)(?: #\d+)? (?:finished|completed|succeeded)[.!]?$", title, re.I):
        return "/apps/issues?show=done"
    return ""


def human_actionable(item):
    item = item or {}
    if agent_owned(item) or update_history(item):
        return False
    owner = str(item.get("owner") or "").strip()
    kind = str(item.get("kind") or "").strip()
    if item.get("app") == "social" and str(item.get("key") or "").startswith("social-week:"):
        return False
    if kind in ("note", "project-action", "question", "reminder", ""):
        title = str(item.get("title") or "").rsplit(": ", 1)[-1]
        if not item.get("option_list") and item.get("options") in (None, "", "[]") and generic_handoff(title):
            return False
    if owner == "curtis" or kind in ("research-update", "build-complete", "security-alert", "incident"):
        return True
    if kind in INFORMATIONAL_KINDS:
        return False
    return kind in HUMAN_ONLY_KINDS or not kind


def project_review(title):
    """A specific project PR handoff survives unrelated board updates until GitHub confirms closure."""
    note = str(title or "").rsplit(": ", 1)[-1]
    match = re.fullmatch(r"(?:(?:review (?:and|&) )?merge (?:PR|pull request) #(\d+)"
                         r"|review (?:PR|pull request) #(\d+)(?: (?:and|&) merge)?)(?: if satisfied)?[.!]?", note, re.I)
    return int(match[1] or match[2]) if match else None


def action_url(item):
    """Return the authoritative tap target for an actionable item.

    Studio questions always open their answer card.  Their optional destination is
    reference material rendered inside that card, never the notification action.
    Other action kinds retain the route chosen by their owning app.
    """
    item = item or {}
    key = str(item.get("key") or "")
    if item.get("kind") == "question" and key.startswith("studio-q:"):
        question_id = key.removeprefix("studio-q:")
        if question_id.isdigit():
            return f"/apps/issues/questions?first={int(question_id)}"
    return clean_url(item.get("url"))


def clean_url(url):
    """Only a real address: a path starting with / or a full http(s) link. Anything else (such as instruction
    text that was stored by mistake) becomes empty, so the list opens its default page."""
    url = str(url or "").strip()
    if url.startswith("/") and not url.startswith("//"):
        return url
    if url.startswith(("http://", "https://")) and " " not in url:
        return url
    return ""


APPS = {"trainer": "Trainer", "studio": "Studio", "logbook": "Logbook", "media": "Media", "memory": "Memory",
        "assistant": "Assistant", "kitchen": "Kitchen"}

_sources = []
_ticks = []
_clock_ticks = []
_refreshers = []
REFRESH_SECONDS = 600
_refreshed = {}  # (app, user_id) -> when it last ran


def add_refresh(app, fn, wait=0):
    """fn(user_id): run when he opens For you or Today, at most every REFRESH_SECONDS, to tidy posted items that are
    no longer true (a pull request since merged), without waiting for the hourly clock. wait: seconds to wait for
    it before showing the list (so what he sees is current); it carries on in the background if slower."""
    _refreshers.append((app, fn, wait))


def refresh(user_id, now=None):
    """Start the due refreshers for this person in the background. Never waits, never raises."""
    import threading

    now = now or time.time()
    started = []
    for app, fn, wait in _refreshers:
        if not user_id or now - _refreshed.get((app, user_id), 0) < REFRESH_SECONDS:
            continue
        _refreshed[(app, user_id)] = now

        def run(fn=fn, app=app):
            from database import reset_current_user_id, set_current_user_id
            token = set_current_user_id(user_id)
            try:
                fn(user_id)
            except Exception as exc:
                print(f"Warning: {app} refresh failed: {exc!r}")
            finally:
                reset_current_user_id(token)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        started.append((thread, wait))
    deadline = time.time() + max([w for _, w in started] or [0])
    for thread, wait in started:
        if wait:
            thread.join(max(0, deadline - time.time()))


def add_tick(app, fn):
    """fn(user_id): run every hour by the clock (/cron/notify-tick) for each person with push on, to post anything
    due by time (a recovery check-in after a couple of days, a to-do due today)."""
    _ticks.append((app, fn))


def ticks():
    return list(_ticks)


def add_clock_tick(app, fn):
    """fn(): work that runs once per clock request, rather than once per person with push enabled."""
    _clock_ticks.append((app, fn))


def clock_ticks():
    return list(_clock_ticks)


_startables = []


def add_startable(app, fn):
    """fn(user_id, admin) -> [{"id", "title", "status", "priority", "start_url"}]: things Claude could start on now
    (the Now screen's "Ready to start"; start_url is the address its Start now button posts to)."""
    _startables.append((app, fn))


def startables(user_id, admin=False):
    out = []
    for app, fn in _startables:
        try:
            out += [dict(i, app=app, app_label=APPS.get(app, app.title())) for i in fn(user_id, admin) or []]
        except Exception as exc:
            print(f"Warning: startable items from {app} unavailable: {exc!r}")
    return out


def add_source(app, fn):
    """fn(user_id, admin) -> [{"title", "sub", "url"}]: live items. Errors are ignored (logged)."""
    _sources.append((app, fn))


class NotifyStore:
    def __init__(self, db):
        self.db, self._ready = db, False
        self.github_evidence = None
        self.after_post = None  # set by routes.configure: push what was just posted (core/notify/push.py)

    def _conn(self):
        """The connection, with the table made on first use (after the live database is restored, not before)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_notifications)")}
            for column, kind in (("minutes", "INTEGER"), ("options", "TEXT DEFAULT ''"), ("reply_to", "TEXT DEFAULT ''"),
                                 ("answer", "TEXT"), ("answered_at", "REAL"), ("answer_read_at", "REAL"),
                                 ("owner", "TEXT DEFAULT ''"), ("dismissed_by", "TEXT DEFAULT ''"),
                                 ("dismiss_reason", "TEXT DEFAULT ''")):
                if column not in have:  # older tables
                    conn.execute(f"ALTER TABLE dieter_notifications ADD COLUMN {column} {kind}")
            self._repair_urls(conn)
            self.db._commit()
            self._ready = True
        return conn

    @staticmethod
    def _repair_urls(conn):
        """Studio #368: some rows stored instruction text in url. Keep real addresses, blank the rest, and retire
        the one-per-report laptop notes (one 'laptop is offline' item replaces them)."""
        conn.execute("UPDATE dieter_notifications SET done_at = ? WHERE key LIKE 'missing-runner:report:%' "
                     "AND done_at IS NULL AND dismissed_at IS NULL", (time.time(),))
        rows = conn.execute("SELECT id, url FROM dieter_notifications WHERE url != '' AND url NOT LIKE '/%' "
                            "AND url NOT LIKE 'http://%' AND url NOT LIKE 'https://%'").fetchall()
        for row in rows:
            conn.execute("UPDATE dieter_notifications SET url = '' WHERE id = ?", (row["id"],))

    def post(self, user_id, app, key, title, url="", body="", kind="", push=False, due_at=None, minutes=None,
             options=None, reply_to="", owner=""):
        """Add an item, or refresh one still waiting with the same key. Returns its id, or None when he already
        finished or dismissed that key. owner: "" (his, or the agents' when kind is in AGENT_OWNED_KINDS), "curtis"
        or "agents" (Studio #250)."""
        if not user_id:
            return None
        owner = owner if owner in ("curtis", "agents") else ""
        url = action_url({"kind": kind, "key": key, "url": url})
        now = time.time()
        conn = self._conn()
        if kind == "usage_warning":
            self._supersede_usage_warnings(conn, user_id, key, title)
        row = conn.execute("SELECT id, done_at, dismissed_at FROM dieter_notifications WHERE user_id = ? AND key = ?",
                           (user_id, key)).fetchone()
        if row:
            if row["done_at"] or row["dismissed_at"]:
                return None
            conn.execute("UPDATE dieter_notifications SET title = ?, body = ?, url = ?, minutes = COALESCE(?, minutes) "
                         "WHERE id = ?", (title[:200], body[:500], url, minutes, row["id"]))
            self.db._commit()
            return row["id"]
        cur = conn.execute(
            "INSERT INTO dieter_notifications (user_id, app, kind, key, title, body, url, created_at, due_at, push, minutes, "
            "options, reply_to, owner) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, app, kind, key, title[:200], body[:500], url, now, due_at or now, 1 if push else 0, minutes,
             json.dumps(list(options)) if options else "", reply_to or "", owner))
        self.db._commit()
        if push and self.after_post:
            try:
                self.after_post()
            except Exception as exc:
                print(f"Warning: push after posting failed: {exc!r}")
        return cur.lastrowid

    @staticmethod
    def _usage_warning_identity(key, title=""):
        """Return the allowance window and threshold encoded by UsageMonitor._warn."""
        match = re.search(r":(\d{1,3})$", str(key or ""))
        if match:
            return str(key)[:match.start()], int(match.group(1))
        match = re.search(r"\bat\s+(\d{1,3}(?:\.\d+)?)%", str(title or ""), re.IGNORECASE)
        return str(key or ""), int(float(match.group(1))) if match else None

    def _supersede_usage_warnings(self, conn, user_id, key, title):
        identity, threshold = self._usage_warning_identity(key, title)
        if threshold is None:
            return
        rows = conn.execute(
            "SELECT id, key, title FROM dieter_notifications WHERE user_id = ? AND kind = 'usage_warning' "
            "AND done_at IS NULL AND dismissed_at IS NULL", (user_id,)).fetchall()
        older = []
        for row in rows:
            old_identity, old_threshold = self._usage_warning_identity(row["key"], row["title"])
            if old_identity == identity and old_threshold is not None and old_threshold > threshold:
                older.append(row["id"])
        if older:
            conn.execute("UPDATE dieter_notifications SET dismissed_at = ? WHERE id IN (%s)"
                         % ",".join("?" * len(older)), [time.time()] + older)

    def settled(self, row, github=None):
        """Allowlist of source proofs shared by the tick and single-item connector. Unknown means keep."""
        conn = self._conn()
        user, kind, key = row["user_id"], row["kind"], row["key"]
        if row["options"] not in (None, "", "[]") or row["reply_to"]:
            return ""
        match = re.fullmatch(r"todo:(\d+):(\d{4}-\d\d-\d\d)", key)
        if kind == "todo" and match:
            todo = conn.execute("SELECT status, scheduled_for FROM scheduler_items WHERE id=? AND user_id=?",
                                (match[1], user)).fetchone()
            if not todo or todo["status"] != "open" or str(todo["scheduled_for"])[:10] != match[2]:
                return "To-do completed, removed or rescheduled"
            # The reminder is for one Phoenix day. The scheduler task itself can still be open.
            if match[2] < datetime.now(timezone(timedelta(hours=-7))).date().isoformat():
                return "Reminder day passed"
        if kind == "usage_warning" and key.startswith("usage:"):
            reset = re.search(r":reset:(\d+(?:\.\d+)?):\d+$", key)
            if reset and 0 < float(reset[1]) <= time.time():
                return "Allowance reset"
        if kind == "meal-plan" and row["app"] == "kitchen" and re.fullmatch(r"meal-plan:\d{4}-\d\d-\d\d", key):
            if conn.execute("SELECT 1 FROM dieter_notifications WHERE user_id=? AND app='kitchen' "
                            "AND kind='meal-plan' AND key GLOB 'meal-plan:????-??-??' AND key>? LIMIT 1",
                            (user, key)).fetchone():
                return "Newer meal plan"
        if kind == "build-failure" and row["app"] == "studio" and key.startswith("main-test-failure:"):
            if github and github("deploy", row["created_at"]):
                return "Later main deployment succeeded"
        match = re.fullmatch(r"(ask|project-action):(\d+):([a-f0-9]{10})", key)
        if not match or row["app"] != "assistant":
            return ""
        project, digest = int(match[2]), match[3]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "assistant_board" not in tables:
            return ""
        board = conn.execute("SELECT * FROM assistant_board WHERE user_id=? AND project_id=?",
                             (user, project)).fetchone()
        if not board:
            return ""
        if kind == "question" and match[1] == "ask":
            if (board["question"] and (board["updated_at"] or 0) > row["created_at"]
                    and hashlib.sha1(board["question"].encode()).hexdigest()[:10] != digest):
                return "Project question replaced"
            if (board["waiting_on"] in ("nobody", "claude") and not board["question"]
                    and (board["updated_at"] or 0) >= row["created_at"]):
                return "Project no longer waiting for an answer"
        if kind != "project-action" or match[1] != kind:
            return ""

        def matches(text):
            words = " ".join(str(text or "").split())[:300]
            return hashlib.sha1(words.encode()).hexdigest()[:10] == digest

        note = board["waiting_note"] or ""
        if not matches(note):
            # A later board update can replace the handoff. Verify the original title against its key.
            note = row["title"].rsplit(": ", 1)[-1] if ": " in row["title"] else ""
        pr = project_review(note)
        if matches(note) and pr:
            if github and "assistant_project_home" in tables:
                home = conn.execute("SELECT lives_in FROM assistant_project_home WHERE user_id=? AND project_id=?",
                                    (user, project)).fetchone()
                if home and github("review-finished", home[0], pr):
                    return "Project pull request merged or closed"
            return ""
        actions = conn.execute("SELECT action,status FROM recommended_actions WHERE project_id=? ORDER BY id DESC",
                               (project,))
        for action in actions:
            if matches(action["action"]):
                if action["status"] == "done":
                    return "Project action finished"
                break
        if (matches(note) and (board["updated_at"] or 0) > row["created_at"]
                and board["waiting_on"] != "you"):
            return "Project no longer waiting on this handoff"
        return ""

    def dismiss_settled(self, user_id, item_id, agent, reason):
        conn = self._conn()
        row = conn.execute("SELECT * FROM dieter_notifications WHERE user_id=? AND id=? "
                           "AND done_at IS NULL AND dismissed_at IS NULL", (user_id, item_id)).fetchone()
        if not row:
            raise ValueError("No open item with that id for this user.")
        proof = self.settled(row, self.github_evidence)
        if not proof:
            raise ValueError("The source is still pending or cannot be verified. Approvals and holds stay open.")
        saved = conn.execute("UPDATE dieter_notifications SET dismissed_at=?, dismissed_by=?, dismiss_reason=? "
                             "WHERE user_id=? AND id=? AND done_at IS NULL AND dismissed_at IS NULL",
                             (time.time(), agent, reason, user_id, item_id))
        self.db._commit()
        return {"dismissed": bool(saved.rowcount), "id": item_id, "evidence": proof}

    def reconcile_open(self, user_id=None, github=None):
        """Idempotently clear open notifications whose underlying work changed or was retired."""
        conn = self._conn()
        args = [] if user_id is None else [int(user_id)]
        user_filter = "" if user_id is None else " AND user_id = ?"
        rows = conn.execute(
            "SELECT * FROM dieter_notifications WHERE done_at IS NULL "
            "AND dismissed_at IS NULL" + user_filter + " ORDER BY id", args).fetchall()
        dismiss = set()
        usage = {}
        social_reviews = {}
        for row in rows:
            if row["kind"] == "coordination" or (
                    row["kind"] == "build-failure"
                    and re.match(r"^Pull request #\d+ waits for review\b", row["title"] or "")):
                dismiss.add(row["id"])
            elif self.settled(row, github):
                dismiss.add(row["id"])
            elif row["kind"] == "usage_warning":
                identity, threshold = self._usage_warning_identity(row["key"], row["title"])
                if threshold is not None:
                    usage.setdefault((row["user_id"], identity), []).append((threshold, row["id"]))
            elif row["kind"] == "review" and str(row["key"] or "").startswith("social-week:"):
                social_reviews.setdefault(row["user_id"], []).append(row["id"])
        for warnings in usage.values():
            strictest = min(threshold for threshold, _ in warnings)
            dismiss.update(item_id for threshold, item_id in warnings if threshold > strictest)
        for reviews in social_reviews.values():
            dismiss.update(reviews[:-1])  # query order is oldest first; the newest queue entry represents the action
        if dismiss:
            ids = sorted(dismiss)
            conn.execute("UPDATE dieter_notifications SET dismissed_at = ? WHERE done_at IS NULL "
                         "AND dismissed_at IS NULL AND id IN (%s)" % ",".join("?" * len(ids)), [time.time()] + ids)
            self.db._commit()
        return len(dismiss)

    def done(self, user_id, key):
        """He did the thing (answered, merged): it leaves the list."""
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET done_at = ? WHERE user_id = ? AND key = ? AND done_at IS NULL "
                     "AND dismissed_at IS NULL", (time.time(), user_id, key))
        self.db._commit()

    def done_prefix(self, user_id, prefix, keep_key=None, keep_reviews=False):
        """Close every waiting item whose key starts with prefix (e.g. all of one project's questions),
        except keep_key. A new board handoff does not settle an unrelated PR."""
        if keep_reviews:
            for item in self.posted(user_id):
                if item["key"].startswith(prefix) and item["key"] != keep_key and not project_review(item["title"]):
                    self.done(user_id, item["key"])
            return
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET done_at = ? WHERE user_id = ? AND substr(key, 1, ?) = ? "
                     "AND key != ? AND done_at IS NULL AND dismissed_at IS NULL",
                     (time.time(), user_id, len(prefix), prefix, keep_key or ""))
        self.db._commit()

    def dismiss_prefix(self, user_id, prefix, keep_key=None):
        """Supersede redundant representations of one action without deleting their history."""
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET dismissed_at = ? WHERE user_id = ? AND substr(key, 1, ?) = ? "
                     "AND key != ? AND done_at IS NULL AND dismissed_at IS NULL",
                     (time.time(), user_id, len(prefix), prefix, keep_key or ""))
        self.db._commit()

    def reopen_prefix(self, user_id, prefix):
        """Put previously finished items with this key prefix back in the waiting list."""
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET done_at = NULL, dismissed_at = NULL "
                     "WHERE user_id = ? AND substr(key, 1, ?) = ?",
                     (user_id, len(prefix), prefix))
        self.db._commit()

    def done_kind(self, user_id, kind, keep_key=None):
        """Close every waiting item of this kind (e.g. an older recovery check-in a newer one replaces)."""
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET done_at = ? WHERE user_id = ? AND kind = ? AND key != ? "
                     "AND done_at IS NULL AND dismissed_at IS NULL", (time.time(), user_id, kind, keep_key or ""))
        self.db._commit()

    def dismiss(self, user_id, item_id):
        conn = self._conn()
        cur = conn.execute("UPDATE dieter_notifications SET dismissed_at = ? WHERE id = ? AND user_id = ? "
                           "AND done_at IS NULL AND dismissed_at IS NULL", (time.time(), int(item_id), user_id))
        self.db._commit()
        return cur.rowcount == 1

    def answer(self, user_id, item_id, choice):
        """He tapped one of a question's buttons: save it and clear the note. False if it isn't a waiting question or
        the choice isn't one of its options."""
        conn = self._conn()
        row = conn.execute("SELECT options FROM dieter_notifications WHERE id = ? AND user_id = ? AND done_at IS NULL "
                           "AND dismissed_at IS NULL", (int(item_id), user_id)).fetchone()
        try:
            options = json.loads(row["options"]) if row and row["options"] else []
        except ValueError:
            options = []
        if choice not in options:
            return False
        now = time.time()
        conn.execute("UPDATE dieter_notifications SET answer = ?, answered_at = ?, done_at = ? WHERE id = ?",
                     (choice, now, now, int(item_id)))
        self.db._commit()
        return True

    def answers(self, user_id, sender="", reply_to="", unread=True, mark_read=True):
        """His answers to questions an agent asked (keys note:<sender>:...), oldest first."""
        conn = self._conn()
        sql = "SELECT * FROM dieter_notifications WHERE user_id = ? AND answered_at IS NOT NULL"
        args = [user_id]
        if sender:
            sql += " AND substr(key, 1, ?) = ?"
            args += [len(f"note:{sender}:"), f"note:{sender}:"]
        if reply_to:
            sql += " AND reply_to = ?"
            args.append(reply_to)
        if unread:
            sql += " AND answer_read_at IS NULL"
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY answered_at, id", args).fetchall()]
        if mark_read and rows:
            conn.execute("UPDATE dieter_notifications SET answer_read_at = ? WHERE id IN (%s)"
                         % ",".join("?" * len(rows)), [time.time()] + [r["id"] for r in rows])
            self.db._commit()
        return rows

    def item(self, user_id, key):
        row = self._conn().execute("SELECT * FROM dieter_notifications WHERE user_id = ? AND key = ?",
                                        (user_id, key)).fetchone()
        return dict(row) if row else None

    def posted(self, user_id, now=None):
        """Posted items waiting on him (due by now), newest first."""
        rows = self._conn().execute(
            "SELECT * FROM dieter_notifications WHERE user_id = ? AND done_at IS NULL AND dismissed_at IS NULL "
            "AND due_at <= ? ORDER BY due_at DESC, id DESC", (user_id, now or time.time())).fetchall()
        return [self._view(dict(r)) for r in rows]

    def recent(self, user_id, days=14):
        rows = self._conn().execute(
            "SELECT * FROM dieter_notifications WHERE user_id = ? AND (done_at > ? OR dismissed_at > ?) "
            "ORDER BY COALESCE(done_at, dismissed_at) DESC LIMIT 30",
            (user_id, time.time() - days * 86400, time.time() - days * 86400)).fetchall()
        recent = [self._view(dict(r)) for r in rows]
        cutoff = time.time() - days * 86400
        for item in self.posted(user_id):
            if (item.get("due_at") or 0) > cutoff and (link := update_history(item)):
                recent.append(dict(item, history_url=link))
        return sorted(recent, key=lambda i: i["done_at"] or i["dismissed_at"] or i["due_at"], reverse=True)[:30]

    def _attention(self, item, now):
        """Apply the same source checks at read and delivery time, including before the next hourly tick."""
        if not human_actionable(item):
            return False
        key = item.get("key") or ""
        todo = re.fullmatch(r"todo:(\d+):(\d{4}-\d\d-\d\d)", key)
        if item["kind"] == "todo" and todo:
            row = self._conn().execute("SELECT * FROM scheduler_items WHERE user_id=? AND id=?",
                                       (item["user_id"], todo[1])).fetchone()
            day = datetime.fromtimestamp(now or time.time(), timezone(timedelta(hours=-7))).date().isoformat()
            return bool(row and row["status"] == "open" and day == todo[2] == str(row["scheduled_for"])[:10]
                        and not optional_learning(dict(row)))
        if item["app"] == "studio" and key.startswith("studio-q:") and item["kind"] == "question":
            conn = self._conn()
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='studio_questions'").fetchone():
                question = conn.execute("SELECT answered_at FROM studio_questions WHERE id=?", (key.removeprefix("studio-q:"),)).fetchone()
                if question and question["answered_at"] is not None:
                    return False
        if item["app"] == "assistant" and key.startswith(("ask:", "project-action:")):
            if self.settled(item):
                return False
            pr = project_review(item["title"])
            match = re.fullmatch(r"project-action:(\d+):[a-f0-9]{10}", key)
            if pr and match:
                conn = self._conn()
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='assistant_project_home'").fetchone():
                    home = conn.execute("SELECT lives_in FROM assistant_project_home WHERE user_id=? AND project_id=?",
                                        (item["user_id"], match[1])).fetchone()
                    if home and re.fullmatch(r"github:[\w.-]+/[\w.-]+", home[0]):
                        repo = home[0].removeprefix("github:")
                        item.update(url=f"https://github.com/{repo}/pull/{pr}", kind="merge",
                                    body="Review the changes and merge if satisfied.",
                                    review_key=f"merge:{repo.lower()}:{pr}")
        return True

    def to_push(self, now=None):
        """Human-actionable posted items marked for push, recomputed immediately before delivery."""
        rows = self._conn().execute(
            "SELECT * FROM dieter_notifications WHERE push = 1 AND pushed_at IS NULL AND done_at IS NULL "
            "AND dismissed_at IS NULL AND due_at <= ? ORDER BY due_at", (now or time.time(),)).fetchall()
        items = [item for item in map(dict, rows) if self._attention(item, now)]
        ready = []
        for item in items:
            if item.get("review_key") and self.item(item["user_id"], item["review_key"]):
                continue  # The dedicated merge card owns delivery.
            item["url"] = action_url(item)
            ready.append(item)
        return ready

    def mark_pushed(self, item_id):
        conn = self._conn()
        conn.execute("UPDATE dieter_notifications SET pushed_at = ? WHERE id = ?", (time.time(), item_id))
        self.db._commit()

    @staticmethod
    def _view(item):
        item["url"] = action_url(item)
        item["app_label"] = APPS.get(item["app"], item["app"].title())
        item["posted"] = True
        try:
            item["option_list"] = json.loads(item["options"]) if item.get("options") else []
        except ValueError:
            item["option_list"] = []
        if item.get("kind") == "todo" and str(item.get("key") or "").startswith("todo:"):
            try:
                item["todo_id"] = int(item["key"].split(":", 2)[1])
            except (TypeError, ValueError, IndexError):
                pass
        return item

    def incidents(self, user_id, now=None):
        """Waiting system incidents the agents own (Studio #250), newest first: on Studio's Now, not on his To do."""
        if not user_id:
            return []
        return [item for item in self.posted(user_id, now=now) if agent_owned(item)]

    def for_you(self, user_id, admin=False, now=None):
        """Everything waiting on him: posted items first (newest first), then the live counts. System incidents the
        agents own stay off it (Studio #250); incidents() lists them."""
        if not user_id:
            return []
        items = [item for item in self.posted(user_id, now=now) if self._attention(item, now)]
        for app, fn in _sources:
            try:
                for live in fn(user_id, admin) or []:
                    item = dict(live, app=app, app_label=APPS.get(app, app.title()), posted=False)
                    if human_actionable(item):
                        items.append(item)
            except Exception as exc:  # one app's trouble never hides the rest
                print(f"Warning: notifications from {app} unavailable: {exc!r}")
        # A due to-do changes presentation from Today to Overdue without becoming a second action. Live sources
        # are appended last, so they replace the older posted representation while preserving its history.
        deduped = []
        positions = {}
        for item in items:
            todo_id = item.get("todo_id")
            key = item.get("key") or ""
            if todo_id is not None:
                identity = (item["app"], int(todo_id))
            elif key.startswith(("studio-q:", "merge:")) or item.get("review_key"):
                identity = item.get("review_key") or key
            else:
                deduped.append(item)
                continue
            if identity not in positions:
                positions[identity] = len(deduped)
                deduped.append(item)
            elif todo_id is not None or (key.startswith("merge:") and item.get("posted")):
                deduped[positions[identity]] = item
        return deduped

    def count(self, user_id, admin=False):
        return len(self.for_you(user_id, admin))
