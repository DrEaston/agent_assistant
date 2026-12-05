"""Builds from the Chat page (docs/chat_plan.md, step 3): Claude Code answers in the same conversation.

When he asks for something built, fixed, approved or merged, Dieter starts the `claude-chat` GitHub workflow at once
(workflow_dispatch). It runs Claude Code on his Claude subscription; the run fetches the conversation from Dieter,
does the work (branch, tests, pull request), and posts its reply back here. Builds run on GitHub, so a Dieter deploy
or restart doesn't stop one; several can run at once.

The repository is public, so its Actions pages are too: nothing personal goes in the workflow's inputs (only a build
number). The run reads the conversation from Dieter with DIETER_BUILD_TOKEN, a secret GitHub masks; Claude's
transcript isn't printed. Messages sent while restricted memories were unlocked never leave Dieter.

Settings (environment): DIETER_GITHUB_TOKEN (a fine-grained token: this repository, Actions read and write) to start
the workflow; DIETER_BUILD_TOKEN (shared with the workflow) for its calls back.
"""

import hmac
import json
import os
import time

from database import get_current_user_id

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"
WORKFLOW = "claude-chat.yml"
STATUSES = {"starting": "Starting", "working": "Claude is working on it", "replied": "Claude replied",
            "failed": "Didn't finish", "not_set_up": "Not set up yet"}
CONTEXT_MESSAGES = 30
STALE_SECONDS = 2 * 3600  # a run that never called back

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_chat_builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    request TEXT DEFAULT '',
    status TEXT DEFAULT 'starting',
    pull_request INTEGER,
    run_url TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_chat_builds_chat ON dieter_chat_builds (chat_id, id);
"""


def ready():
    """What's missing before builds can start ([] when they can)."""
    return [name for name in ("DIETER_GITHUB_TOKEN", "DIETER_BUILD_TOKEN") if not (os.getenv(name) or "").strip()]


def token_ok(given):
    secret = (os.getenv("DIETER_BUILD_TOKEN") or "").strip()
    return bool(secret) and hmac.compare_digest(secret.encode(), str(given or "").encode())


def _dispatch(build_id):
    """Start the workflow for this build. Raises with a short reason when GitHub says no."""
    import httpx

    r = httpx.post(f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches", timeout=10,
                   headers={"Authorization": f"Bearer {os.getenv('DIETER_GITHUB_TOKEN', '').strip()}",
                            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                   json={"ref": "main", "inputs": {"build_id": str(int(build_id))}})
    if r.status_code != 204:
        raise RuntimeError(f"GitHub said {r.status_code}")


class Builds:
    def __init__(self, db, chats, dispatch=None):
        self.db = db
        self.chats = chats  # ChatStore
        self.dispatch = dispatch or _dispatch
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def _row(self, build_id):
        row = self._conn().execute("SELECT * FROM dieter_chat_builds WHERE id = ?", (int(build_id),)).fetchone()
        return dict(row) if row else None

    def _set(self, build_id, **fields):
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._conn().execute(f"UPDATE dieter_chat_builds SET {sets} WHERE id = ?", (*fields.values(), int(build_id)))
        self.db._commit()

    def start(self, chat_id, request):
        """His request goes to Claude Code (as him: get_current_user_id). Returns the build, with what to tell him."""
        self.chats.chat(chat_id)  # his conversation, or NotFound
        now = time.time()
        conn = self._conn()
        cur = conn.execute("INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at) "
                           "VALUES (?, ?, ?, 'starting', ?, ?)",
                           (int(chat_id), get_current_user_id(), str(request or "")[:2000], now, now))
        self.db._commit()
        build_id = cur.lastrowid
        missing = ready()
        if missing:
            self._set(build_id, status="not_set_up")
            return {**self._row(build_id), "say": "Builds from the chat aren't set up yet (" + ", ".join(missing)
                    + " missing), so Claude can't start this now. It's saved here; the twice-a-day Claude run picks "
                      "up Studio requests in the meantime."}
        try:
            self.dispatch(build_id)
        except Exception as exc:
            self._set(build_id, status="failed")
            return {**self._row(build_id), "say": f"I couldn't start Claude Code ({exc}). Try again in a minute."}
        return {**self._row(build_id), "say": "Sent to Claude Code. It'll reply right here, usually within a few "
                                              "minutes; you can keep chatting meanwhile."}

    def active(self, chat_id):
        rows = self._conn().execute(
            "SELECT id, status, pull_request, run_url, created_at FROM dieter_chat_builds WHERE chat_id = ? AND "
            "status IN ('starting', 'working') AND created_at > ? ORDER BY id", (int(chat_id), time.time() - STALE_SECONDS))
        return [dict(r) for r in rows.fetchall()]

    def running(self, user_id):
        """Every build of his still going, newest first, with its conversation's title (the Now screen)."""
        rows = self._conn().execute(
            "SELECT b.id, b.chat_id, b.status, b.pull_request, b.run_url, b.created_at, b.request, c.title "
            "FROM dieter_chat_builds b LEFT JOIN dieter_chats c ON c.id = b.chat_id "
            "WHERE b.user_id = ? AND b.status IN ('starting', 'working') AND b.created_at > ? ORDER BY b.id DESC",
            (user_id, time.time() - STALE_SECONDS))
        return [dict(r) for r in rows.fetchall()]

    def latest(self, chat_id):
        """This conversation's newest build, with its status in words (a run that never called back: didn't finish)."""
        row = self._conn().execute(
            "SELECT id, status, pull_request, run_url, created_at FROM dieter_chat_builds WHERE chat_id = ? "
            "ORDER BY id DESC LIMIT 1", (int(chat_id),)).fetchone()
        if not row:
            return None
        build = dict(row)
        if build["status"] in ("starting", "working") and build["created_at"] <= time.time() - STALE_SECONDS:
            build["status"] = "failed"
        build["running"] = build["status"] in ("starting", "working")
        build["label"] = STATUSES.get(build["status"], build["status"])
        return build

    def for_run(self, build_id):
        """What the workflow reads (it has checked DIETER_BUILD_TOKEN): the request and the conversation so far,
        without anything sent while restricted memories were unlocked."""
        build = self._row(build_id)
        if not build:
            return None
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(build["user_id"])
        try:
            chat = self.chats.chat(build["chat_id"])
            messages = [m for m in self.chats.messages(build["chat_id"]) if not m["private"]]
            earlier = self._conn().execute(
                "SELECT id, request, status, pull_request FROM dieter_chat_builds WHERE chat_id = ? AND id < ? "
                "ORDER BY id DESC LIMIT 10", (build["chat_id"], build["id"])).fetchall()
        finally:
            reset_current_user_id(token)
        return {"build_id": build["id"], "request": build["request"], "chat_title": chat["title"],
                "conversation": [{"role": m["role"], "text": m["text"]} for m in messages[-CONTEXT_MESSAGES:]],
                "earlier_builds": [dict(r) for r in earlier]}

    def update(self, build_id, status="", reply="", pull_request=None, run_url="", title="", what="",
               post_ready=None):
        """The workflow calling back: progress, or its reply (added to the conversation as Dieter's). A pull request
        whose tests passed goes in his For you list (post_ready(user_id, number, title, what))."""
        build = self._row(build_id)
        if not build:
            return None
        fields = {}
        if run_url:
            fields["run_url"] = str(run_url)[:300]
        if pull_request:
            fields["pull_request"] = int(pull_request)
        if reply:
            fields["status"] = "failed" if status == "failed" else "replied"
        elif status in ("working", "failed"):
            fields["status"] = status
        if fields:
            self._set(build_id, **fields)
        if reply:
            from database import reset_current_user_id, set_current_user_id

            token = set_current_user_id(build["user_id"])
            try:
                self.chats.add(build["chat_id"], "assistant", str(reply)[:8000],
                               actions=[{"type": "build", "pull_request": fields.get("pull_request"),
                                         "run_url": fields.get("run_url", build["run_url"])}])
                if pull_request and title and post_ready:
                    post_ready(build["user_id"], int(pull_request), str(title)[:120], str(what or "")[:300])
            finally:
                reset_current_user_id(token)
        return self._row(build_id)


def parse_reply(text):
    """The run's reply file: JSON with reply, pull_request, title, what; or plain text."""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    return {"reply": str(text or "")}
