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
import re
import time

from database import get_current_user_id

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"
WORKFLOW = "claude-chat.yml"
STATUSES = {"starting": "Starting", "working": "Claude is working on it", "replied": "Claude replied",
            "failed": "Didn't finish", "not_set_up": "Not set up yet"}
CONTEXT_MESSAGES = 30
BRANCH_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")
FRESH = re.compile(r"\b(start fresh|start over|new pull request|new pr|from scratch)\b", re.I)
NAMED_PR = re.compile(r"(?:\bon|#|pull request|\bpr)\s*#?(\d{1,6})\b", re.I)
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
CREATE TABLE IF NOT EXISTS dieter_build_work (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    origin TEXT DEFAULT 'chat',
    origin_id INTEGER,
    branch TEXT DEFAULT '',
    pull_request INTEGER,
    state TEXT DEFAULT 'open',
    notes TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_build_work_origin ON dieter_build_work (origin, origin_id, id);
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


# Read by Claude Code with the conversation (the workflow's prompt says to read this file).
FOLLOW_UP_NOTE = (
    "Follow-ups: if \"work\" is here with \"continue\": true, this continues earlier work and you are already on its "
    "branch. Read its \"notes\" (where you left off), `git log main..HEAD` and the pull request (`gh pr view`) first, "
    "push new commits to that branch (don't open another pull request), and update the pull request description if "
    "what it does changed. Say in your reply which pull request you continued and what you changed this time. If "
    "\"work\" is missing but \"last_work\" is here, that earlier work was merged or closed: start a new branch from "
    "main, using its notes only to know what \"it\" or \"that\" means. A hello, or a question with nothing to build, "
    "is just answered (no branch). Besides reply, pull_request, title and what, .dieter-reply.json also takes "
    "\"branch\" (the branch you pushed, or null) and \"notes\" (where you left off for the next run: what's done, "
    "what's left, any decision he made; short; nothing personal).")


def _pr_state(work):
    """'open', 'merged' or 'closed' for a piece of work's pull request (None when GitHub can't say)."""
    import httpx

    headers = {"Authorization": f"Bearer {os.getenv('DIETER_GITHUB_TOKEN', '').strip()}",
               "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    base = f"https://api.github.com/repos/{REPO}/pulls"
    if work.get("pull_request"):
        r = httpx.get(f"{base}/{int(work['pull_request'])}", headers=headers, timeout=10)
        pr = r.json() if r.status_code == 200 else None
    elif work.get("branch"):
        r = httpx.get(base, params={"head": f"{REPO.split('/')[0]}:{work['branch']}", "state": "all"},
                      headers=headers, timeout=10)
        found = r.json() if r.status_code == 200 else []
        pr = found[0] if found else None
    else:
        return None
    if not pr:
        return None
    return "merged" if pr.get("merged_at") else ("open" if pr.get("state") == "open" else "closed")


class Builds:
    def __init__(self, db, chats, dispatch=None, pr_state=None):
        self.db = db
        self.chats = chats  # ChatStore
        self.dispatch = dispatch or _dispatch
        self.pr_state = pr_state or _pr_state
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            if "work_id" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN work_id INTEGER")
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

    # --- Work: one branch and one pull request that follow-ups carry on (docs/build_followups_plan.md, part 2) ---

    def _work(self, work_id):
        row = self._conn().execute("SELECT * FROM dieter_build_work WHERE id = ?", (int(work_id),)).fetchone()
        return dict(row) if row else None

    def _refresh(self, work):
        """Ask GitHub whether this work's pull request is still open; mark it merged or closed if not."""
        if work["state"] != "open" or not (work["pull_request"] or work["branch"]):
            return work
        try:
            state = self.pr_state(work)
        except Exception:
            state = None  # can't tell: leave it as it was
        if state in ("merged", "closed"):
            self._conn().execute("UPDATE dieter_build_work SET state = ?, updated_at = ? WHERE id = ?",
                                 (state, time.time(), work["id"]))
            self.db._commit()
            work = self._work(work["id"])
        return work

    def work_for(self, origin, origin_id, request="", fresh=False):
        """(work to continue or None, the newest earlier work). Open work from the same place is continued: the one
        his message names ("on 120, ..."), else the newest. Merged or closed work, or "start fresh", means new work,
        but the newest earlier work still tells Claude what "it" is."""
        rows = self._conn().execute(
            "SELECT * FROM dieter_build_work WHERE origin = ? AND origin_id = ? AND user_id = ? ORDER BY id DESC LIMIT 10",
            (origin, int(origin_id), get_current_user_id())).fetchall()
        works = [self._refresh(dict(r)) for r in rows[:5]]
        last = works[0] if works else None
        if fresh or FRESH.search(str(request or "")):
            return None, last
        opened = [w for w in works if w["state"] == "open"]
        named = {int(n) for n in NAMED_PR.findall(str(request or ""))}
        pick = next((w for w in opened if w["pull_request"] in named), None) or (opened[0] if opened else None)
        return pick, last

    def continue_work(self, origin, origin_id, request, fresh=False):
        """The one entry point for carrying work on: the chat calls it with the conversation, and a project answer
        (#61) calls it with origin="project". Returns (work to continue or None, the newest earlier work)."""
        work, last = self.work_for(origin, origin_id, request, fresh)
        return work, last

    def start(self, chat_id, request, fresh=False):
        """His request goes to Claude Code (as him: get_current_user_id). Returns the build, with what to tell him.
        A follow-up in a conversation with open work continues that branch and pull request."""
        self.chats.chat(chat_id)  # his conversation, or NotFound
        now = time.time()
        conn = self._conn()
        work, _ = self.continue_work("chat", chat_id, request, fresh)
        cur = conn.execute("INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, "
                           "work_id) VALUES (?, ?, ?, 'starting', ?, ?, ?)",
                           (int(chat_id), get_current_user_id(), str(request or "")[:2000], now, now,
                            work["id"] if work else None))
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
        work = self._work(build["work_id"]) if build.get("work_id") else None
        data = {"instructions": FOLLOW_UP_NOTE, "build_id": build["id"], "request": build["request"], "chat_title": chat["title"],
                "conversation": [{"role": m["role"], "text": m["text"]} for m in messages[-CONTEXT_MESSAGES:]],
                "earlier_builds": [dict(r) for r in earlier]}
        if work:  # continue this branch and pull request
            data["work"] = {"branch": work["branch"], "pull_request": work["pull_request"], "notes": work["notes"],
                            "continue": True}
        else:  # new work; the last piece (merged or not) says what "it" refers to
            row = self._conn().execute(
                "SELECT branch, pull_request, state, notes FROM dieter_build_work WHERE origin = 'chat' AND "
                "origin_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (build["chat_id"], build["user_id"])).fetchone()
            if row:
                data["last_work"] = dict(row)
        return data

    def _save_work(self, build, branch, pull_request, notes):
        """After a run: remember its branch, pull request and "where I left off" as the work follow-ups continue."""
        branch = str(branch or "").strip()
        if branch and not BRANCH_OK.match(branch):
            branch = ""
        notes = str(notes or "").strip()[:2000]
        if not (branch or pull_request):
            return
        conn = self._conn()
        now = time.time()
        if build.get("work_id"):
            work_id = build["work_id"]
            conn.execute("UPDATE dieter_build_work SET branch = COALESCE(NULLIF(?, ''), branch), "
                         "pull_request = COALESCE(?, pull_request), notes = CASE WHEN ? != '' THEN ? ELSE notes END, "
                         "updated_at = ? WHERE id = ?", (branch, pull_request, notes, notes, now, work_id))
        else:
            cur = conn.execute("INSERT INTO dieter_build_work (user_id, origin, origin_id, branch, pull_request, notes, "
                               "created_at, updated_at) VALUES (?, 'chat', ?, ?, ?, ?, ?, ?)",
                               (build["user_id"], build["chat_id"], branch, pull_request, notes, now, now))
            work_id = cur.lastrowid
            conn.execute("UPDATE dieter_chat_builds SET work_id = ? WHERE id = ?", (work_id, build["id"]))
        self.db._commit()
        self._refresh(self._work(work_id))

    def update(self, build_id, status="", reply="", pull_request=None, run_url="", title="", what="",
               post_ready=None, branch="", notes=""):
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
        if reply and status != "failed":
            self._save_work(build, branch, pull_request, notes)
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
