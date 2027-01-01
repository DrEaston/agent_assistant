"""Projects whose work lives outside Dieter (Studio #70): local repos on his PC, or other GitHub repos.

Three small additive tables (made on first use):
- assistant_project_home: where a project's work lives ("dieter" when there's no row, "local:calcium-explorer",
  "github:owner/repo").
- assistant_device_tokens: the tokens a git hook on his PC signs in with. Shown once, stored hashed, revocable.
- assistant_repo_activity: what the hooks reported (commit subjects, branch, number of files; never diffs or file
  contents). Commits in the same repo within 10 minutes of each other share one project note.
"""

import hashlib
import re
import secrets
import time

from core.invitations import PARTNER
from database import get_current_user_id

HOME = "dieter"
BATCH_SECONDS = 600
MAX_COMMITS = 20
REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
LIVES_IN = re.compile(r"^(local:[A-Za-z0-9][A-Za-z0-9._-]{0,99}|github:[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99})$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS assistant_project_home (
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    lives_in TEXT DEFAULT 'dieter',
    PRIMARY KEY (user_id, project_id)
);
CREATE TABLE IF NOT EXISTS assistant_device_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    label TEXT DEFAULT '',
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL,
    last_used REAL,
    revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assistant_repo_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    repo TEXT NOT NULL,
    branch TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    sha TEXT DEFAULT '',
    kind TEXT DEFAULT 'commit',
    files INTEGER DEFAULT 0,
    committed_at REAL,
    received_at REAL,
    note_id INTEGER
);
CREATE TABLE IF NOT EXISTS assistant_device_requests (
    token_id INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    requested_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS assistant_device_tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    tool_name TEXT NOT NULL,
    called_at REAL NOT NULL,
    ok INTEGER DEFAULT 1
);
"""


class Invalid(ValueError):
    pass


def clean_lives_in(text):
    """"dieter", "local:name" or "github:owner/repo" (a bare name means local); raises Invalid otherwise."""
    value = " ".join(str(text or "").split())
    if not value or value.lower() == HOME:
        return HOME
    if ":" not in value:
        value = "local:" + value
    kind, _, rest = value.partition(":")
    value = kind.lower() + ":" + rest.strip()
    if not LIVES_IN.match(value):
        raise Invalid("Lives in is dieter, local:<repo name> or github:<owner>/<repo>.")
    return value


def repo_of(lives_in):
    """The repo name a "lives in" value watches ("" for dieter)."""
    return (lives_in or "").partition(":")[2].lower() if lives_in and lives_in != HOME else ""


def label_for(lives_in):
    if not lives_in or lives_in == HOME:
        return ""
    kind, _, rest = lives_in.partition(":")
    return f"{rest} on your PC" if kind == "local" else f"{rest} on GitHub"


def _hash(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _text(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _whole(value):
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


class Repos:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        # Check-ins create fresh Repos instances. Repeating executescript would
        # implicitly commit any pending work on the shared connection.
        return self.db.run_schema_once("assistant_repos", SCHEMA)

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first.")
        return user

    # --- where a project's work lives ---

    def lives_in(self, project_id):
        row = self._conn().execute("SELECT lives_in FROM assistant_project_home WHERE user_id = ? AND project_id = ?",
                                   (self._user(), int(project_id))).fetchone()
        return (row["lives_in"] if row else "") or HOME

    def homes(self):
        """{project_id: lives_in} for the projects that don't live in Dieter."""
        return {r["project_id"]: r["lives_in"] for r in self._conn().execute(
            "SELECT project_id, lives_in FROM assistant_project_home WHERE user_id = ? AND lives_in != ?",
            (self._user(), HOME))}

    def set_lives_in(self, project_id, text):
        value = clean_lives_in(text)
        if not self.db.get_project_by_id(int(project_id)):
            raise Invalid(f"There's no project {project_id}.")
        self._conn().execute(
            "INSERT INTO assistant_project_home (user_id, project_id, lives_in) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, project_id) DO UPDATE SET lives_in = excluded.lives_in",
            (self._user(), int(project_id), value))
        self.db._commit()
        return value

    def project_for_repo(self, user_id, repo):
        """The project whose "lives in" names this repo (local:name, or github:owner/name by its last part)."""
        repo = repo.lower()
        for row in self._conn().execute(
                "SELECT project_id, lives_in FROM assistant_project_home WHERE user_id = ? AND lives_in != ? "
                "ORDER BY project_id", (user_id, HOME)):
            if row["lives_in"].partition(":")[2].lower().rpartition("/")[2] == repo:
                return row["project_id"]
        return None

    def last_activity(self, project_id):
        """{repo, subjects, when} for the project's latest activity, or None."""
        conn = self._conn()
        row = conn.execute("SELECT repo, received_at FROM assistant_repo_activity WHERE user_id = ? AND project_id = ? "
                           "ORDER BY id DESC LIMIT 1", (self._user(), int(project_id))).fetchone()
        if not row:
            return None
        subjects = [r["subject"] for r in conn.execute(
            "SELECT subject FROM assistant_repo_activity WHERE user_id = ? AND project_id = ? AND repo = ? "
            "ORDER BY id DESC LIMIT 3", (self._user(), int(project_id), row["repo"]))]
        return {"repo": row["repo"], "subjects": subjects, "at": row["received_at"], "when": ago(row["received_at"])}

    # --- device tokens ---

    def create_token(self, label=""):
        """A new token, returned once (only its hash is kept)."""
        token = "dtr_" + secrets.token_urlsafe(32)
        self._conn().execute("INSERT INTO assistant_device_tokens (user_id, label, token_hash, created_at) VALUES (?, ?, ?, ?)",
                             (self._user(), _text(label, 60) or "My PC", _hash(token), time.time()))
        self.db._commit()
        return token

    def tokens(self):
        return [dict(r, last=ago(r["last_used"]) if r["last_used"] else "never used")
                for r in self._conn().execute("SELECT id, label, created_at, last_used FROM assistant_device_tokens "
                                              "WHERE user_id = ? AND revoked = 0 ORDER BY id", (self._user(),))]

    def revoke_token(self, token_id):
        with self.db._write_lock:
            self._conn().execute("UPDATE assistant_device_tokens SET revoked = 1 WHERE id = ? AND user_id = ?",
                                 (int(token_id), self._user()))
            self.db._commit()

    def unique_device_id(self, user_id, label):
        """Return the token id only when one unrevoked device matches for this user."""
        # Keep the shared connection locked through fetch, just as for connector_user.
        # The schema lock in _conn() alone ends before simultaneous check-ins run this query.
        with self.db._write_lock:
            rows = self._conn().execute(
                "SELECT id FROM assistant_device_tokens WHERE user_id = ? AND revoked = 0 "
                "AND lower(trim(label)) = lower(trim(?)) LIMIT 2", (int(user_id), label)).fetchall()
        return rows[0]["id"] if len(rows) == 1 else None

    def user_for_token(self, token):
        """The user id a device token belongs to (None when unknown or revoked); notes it was used."""
        token = str(token or "").strip()
        if not token.startswith("dtr_"):
            return None
        conn = self._conn()
        row = conn.execute("SELECT t.id, t.user_id FROM assistant_device_tokens t JOIN users u ON u.id=t.user_id "
                           "WHERE t.token_hash=? AND t.revoked=0 AND u.role<>?",
                           (_hash(token), PARTNER)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE assistant_device_tokens SET last_used = ? WHERE id = ?", (time.time(), row["id"]))
        self.db._commit()
        return row["user_id"]

    def connector_user(self, token):
        """A signed-in user for a device-token MCP call, tagged so every tool call can be audited."""
        token = str(token or "").strip()
        if not token.startswith("dtr_"):
            return None
        # Serialize the throttle check and write with other check-ins and revocation.
        with self.db._write_lock:
            conn = self._conn()
            row = conn.execute("SELECT id, user_id, last_used FROM assistant_device_tokens "
                               "WHERE token_hash = ? AND revoked = 0", (_hash(token),)).fetchone()
            if not row:
                return None
            user = self.db.get_user_by_id(row["user_id"])
            if not user or user["status"] != "active" or user["role"] in ("guest", PARTNER):
                return None
            now = time.time()
            # A writer may have started work before taking the commit lock.
            # Leave its transaction alone and refresh last_used on the next poll.
            if not conn.in_transaction and (not row["last_used"] or now - row["last_used"] >= 60):
                conn.execute("UPDATE assistant_device_tokens SET last_used = ? WHERE id = ?", (now, row["id"]))
                self.db._commit()
            return dict(user, connector_app="Codex worker", device_token_id=row["id"])

    def audit_tool_call(self, user, tool_name, ok=True):
        """Record only which tool a worker token used, never its arguments or result."""
        token_id = (user or {}).get("device_token_id")
        if not token_id:
            return
        # Worker threads share one SQLite connection. Locking only the commit
        # lets another audit insert run while this transaction is closing.
        with self.db._write_lock:
            self._conn().execute(
                "INSERT INTO assistant_device_tool_calls (token_id,user_id,tool_name,called_at,ok) VALUES (?,?,?,?,?)",
                (int(token_id), int(user["id"]), _text(tool_name, 100), time.time(), 1 if ok else 0))
            self.db._commit()

    def authorize_request(self, token, purpose, now=None, minimum_interval=2):
        """Authenticate and rate-limit a device token for a small machine endpoint."""
        token = str(token or "").strip()
        if not token.startswith("dtr_"):
            return None, "unauthorized"
        now = time.time() if now is None else float(now)
        conn = self._conn()
        row = conn.execute("SELECT id,user_id FROM assistant_device_tokens WHERE token_hash=? AND revoked=0",
                           (_hash(token),)).fetchone()
        if not row:
            return None, "unauthorized"
        recent = conn.execute(
            "SELECT requested_at FROM assistant_device_requests WHERE token_id=? AND purpose=? ORDER BY requested_at DESC LIMIT 1",
            (row["id"], purpose)).fetchone()
        if recent and now - recent["requested_at"] < minimum_interval:
            return None, "rate_limited"
        conn.execute("INSERT INTO assistant_device_requests (token_id,purpose,requested_at) VALUES (?,?,?)",
                     (row["id"], purpose, now))
        conn.execute("UPDATE assistant_device_tokens SET last_used=? WHERE id=?", (now, row["id"]))
        self.db._commit()
        return row["user_id"], None

    # --- activity ---

    def record(self, body, now=None):
        """One post from a hook, for the current user. body: {repo, branch, kind: commit|session, commits: [{subject,
        sha, files_changed, timestamp}]} (a single commit may be given at the top level). Only these small fields are
        read: nothing of a diff or a file. Returns {"mapped": bool, "project_id", "commits"}."""
        now = now or time.time()
        user = self._user()
        body = body if isinstance(body, dict) else {}
        repo = _text(body.get("repo"), 100)
        if not REPO_NAME.match(repo):
            raise Invalid("Which repo? (repo: its folder name)")
        commits = body.get("commits")
        if not isinstance(commits, list):
            commits = [body]
        commits = [c for c in commits if isinstance(c, dict)][:MAX_COMMITS]
        if not commits:
            raise Invalid("No commits in that post.")
        project_id = self.project_for_repo(user, repo)
        if project_id is None:
            return {"mapped": False, "commits": 0}
        kind = "session" if body.get("kind") == "session" else "commit"
        branch = _text(body.get("branch"), 100)
        conn = self._conn()
        added = 0
        for c in commits:
            subject = _text(c.get("subject"), 200) or ("Claude session ended" if kind == "session" else "(no message)")
            sha = _text(c.get("sha"), 40)
            if sha and conn.execute("SELECT 1 FROM assistant_repo_activity WHERE user_id = ? AND repo = ? AND sha = ? "
                                    "AND kind = ?", (user, repo, sha, kind)).fetchone():
                continue  # the same commit posted twice
            try:
                committed = float(c.get("timestamp") or now)
            except (TypeError, ValueError):
                committed = now
            conn.execute(
                "INSERT INTO assistant_repo_activity (user_id, project_id, repo, branch, subject, sha, kind, files, "
                "committed_at, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user, project_id, repo, branch, subject, sha, kind, _whole(c.get("files_changed", body.get("files_changed"))),
                 committed, now))
            added += 1
        if added:
            self._write_note(user, project_id, repo, now)
        self.db._commit()
        return {"mapped": True, "project_id": project_id, "commits": added}

    def _write_note(self, user, project_id, repo, now):
        """One note per repo per burst: commits within 10 minutes of the one before join the same note."""
        conn = self._conn()
        rows = conn.execute("SELECT * FROM assistant_repo_activity WHERE user_id = ? AND project_id = ? AND repo = ? "
                            "ORDER BY id DESC LIMIT 60", (user, project_id, repo)).fetchall()
        burst = []
        for row in rows:  # newest first; stop at the first gap over 10 minutes
            if burst and burst[-1]["received_at"] - row["received_at"] > BATCH_SECONDS:
                break
            burst.append(row)
        burst.reverse()
        note_id = next((r["note_id"] for r in burst if r["note_id"]), None)
        text = note_text(repo, burst)
        if note_id and conn.execute("SELECT 1 FROM notes WHERE id = ?", (note_id,)).fetchone():
            conn.execute("UPDATE notes SET content = ?, created_at = datetime('now') WHERE id = ?", (text, note_id))
        else:
            note_id = conn.execute("INSERT INTO notes (project_id, content) VALUES (?, ?)", (project_id, text)).lastrowid
        conn.execute("UPDATE assistant_repo_activity SET note_id = ? WHERE id IN (%s)" % ",".join(str(r["id"]) for r in burst),
                     (note_id,))


def note_text(repo, rows):
    """"calcium-explorer: 3 commits: first; second; third" (a Claude session end is added at the end)."""
    commits = [r["subject"] for r in rows if r["kind"] == "commit"]
    sessions = [r for r in rows if r["kind"] == "session"]
    parts = []
    if commits:
        shown = "; ".join(commits[:6]) + (f"; and {len(commits) - 6} more" if len(commits) > 6 else "")
        parts.append(f"{len(commits)} commit{'s' if len(commits) != 1 else ''}: {shown}")
    if sessions:
        parts.append("a Claude session ended")
    return f"{repo}: " + ", ".join(parts)


def ago(at):
    minutes = int((time.time() - (at or 0)) / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"
