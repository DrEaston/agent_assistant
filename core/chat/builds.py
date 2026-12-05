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
            "failed": "Didn't finish", "not_set_up": "Not set up yet", "queued": "Waiting its turn"}
MAX_RUNNING = 3  # Claude builds at once, across everything (docs/answer_restarts_plan.md, Decided)
CONTEXT_MESSAGES = 30
BRANCH_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")
FRESH = re.compile(r"\b(start fresh|start over|new pull request|new pr|from scratch)\b", re.I)
NAMED_PR = re.compile(r"(?:\bon|#|pull request|\bpr)\s*#?(\d{1,6})\b", re.I)
PROGRESS_GAP, PROGRESS_KEEP = 5, 30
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
    "what's left, any decision he made; short; nothing personal). When \"project\" is here, .dieter-reply.json also "
    "takes \"project\": {\"note\": what you did, a sentence or two; \"add_actions\": [next steps]; \"done_actions\": "
    "[exact text of open actions you finished]; \"waiting_on\": \"nobody\" (or \"claude\" if more is coming); "
    "\"question\": only if you need him, one short question (it goes to him with a push); \"minutes\": about how long "
    "it takes him}. Dieter applies it to the project. "
    "Progress lines: he sees them on the Now screen while "
    "you work. Post one with `python .github/scripts/dieter_chat.py progress \"<line>\"` (one plain sentence under "
    "100 characters, no code, nothing personal): first the plan, before you change any file (what you understood, "
    "where the change goes, what you're leaving out); then when you choose between two ways or leave something out, "
    "when tests fail and what you try, and when you open or update the pull request.")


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
            if "project_id" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN project_id INTEGER")
            if "progress" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
                conn.execute("ALTER TABLE dieter_chat_builds ADD COLUMN progress TEXT DEFAULT ''")
            have = {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}
            for column, kind in (("report_id", "INTEGER"), ("area", "TEXT DEFAULT ''"), ("rank", "INTEGER DEFAULT 1"),
                                 ("chained", "INTEGER DEFAULT 0"), ("chain_done", "INTEGER DEFAULT 0")):
                if column not in have:  # report_id: the Studio report a build works on; chained: started by chaining;
                    conn.execute(f"ALTER TABLE dieter_chat_builds ADD COLUMN {column} {kind}")  # chain_done: 1 handled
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

    def start(self, chat_id, request, fresh=False, report_id=None, area="", rank=1, chained=False):
        """His request goes to Claude Code (as him: get_current_user_id). Returns the build, with what to tell him.
        A follow-up in a conversation with open work continues that branch and pull request. A Studio report's build
        (report_id) waits its turn instead when 3 builds are going or another build is on the same area."""
        self.chats.chat(chat_id)  # his conversation, or NotFound
        now = time.time()
        conn = self._conn()
        work, _ = self.continue_work("chat", chat_id, request, fresh)
        missing = ready()
        wait = bool(report_id) and not missing and self._must_wait(get_current_user_id(), chat_id, area)
        cur = conn.execute("INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, "
                           "work_id, report_id, area, rank, chained) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (int(chat_id), get_current_user_id(), str(request or "")[:2000],
                            "queued" if wait else "starting", now, now, work["id"] if work else None,
                            report_id, str(area or "")[:60], int(rank), 1 if chained else 0))
        self.db._commit()
        build_id = cur.lastrowid
        if missing:
            self._set(build_id, status="not_set_up")
            return {**self._row(build_id), "say": "Builds from the chat aren't set up yet (" + ", ".join(missing)
                    + " missing), so Claude can't start this now. It's saved here; the twice-a-day Claude run picks "
                      "up Studio requests in the meantime."}
        if wait:
            return {**self._row(build_id), "say": "Claude is busy on other work (at most 3 builds at once, and never "
                    "two on the same area). This one waits its turn and starts by itself."}
        try:
            self.dispatch(build_id)
        except Exception as exc:
            self._set(build_id, status="failed")
            return {**self._row(build_id), "say": f"I couldn't start Claude Code ({exc}). Try again in a minute."}
        return {**self._row(build_id), "say": "Sent to Claude Code. It'll reply right here, usually within a few "
                                              "minutes; you can keep chatting meanwhile."}

    def _must_wait(self, user_id, chat_id, area):
        """3 builds already going, one in this conversation, or (for a report) one on the same area."""
        going = self.running(user_id)
        if len(going) >= MAX_RUNNING or any(b["chat_id"] == int(chat_id) for b in going):
            return True
        area = str(area or "").strip().lower()
        return bool(area) and any(str(self._row(b["id"]).get("area") or "").strip().lower() == area
                                  for b in going if self._row(b["id"]).get("report_id"))

    # --- Project builds: his answer on a project starts Claude on it (docs/answer_restarts_plan.md, step 1) ---

    def _project_chat(self, project_id, name):
        """The one conversation every build on this project replies in (made the first time)."""
        from .store import NotFound

        row = self._conn().execute("SELECT chat_id FROM dieter_chat_builds WHERE project_id = ? AND user_id = ? "
                                   "ORDER BY id DESC LIMIT 1", (int(project_id), get_current_user_id())).fetchone()
        if row:
            try:
                return self.chats.chat(row["chat_id"])["id"]
            except NotFound:
                pass  # he deleted it: make a new one
        return self.chats.create(f"Project: {name}")["id"]

    def start_project(self, project_id, name, asked, answer, unlocked=False):
        """His answer on a project. Starts a build for it unless a check says no. Returns {"started", "queued", "say"}.
        No build when restricted memories are unlocked (nothing from then leaves Dieter) or builds aren't set up: the
        project waits on Claude for the scheduled run, as before. A build already on this project, or three running
        at once, queues this one; it starts when there's room (drain)."""
        if unlocked:
            return {"started": False, "queued": False, "say": "Saved. Restricted memories are unlocked, so Claude "
                    "picks it up at its next scheduled run."}
        if ready():
            return {"started": False, "queued": False, "say": "Saved. Claude picks it up at its next scheduled run."}
        user_id = get_current_user_id()
        chat_id = self._project_chat(project_id, name)
        text = (f"Claude asked: {asked}\n" if asked else "") + f"His answer: {answer}"
        self.chats.add(chat_id, "user", text)
        request = (f"He answered on project #{int(project_id)}. Read the project and his answer in this file "
                   "(\"project\"), then work it the way docs/claude_runs.md says (steps 3 to 6, and all of \"Never, "
                   "in a run\"): one pull request at most, never push to main, and if you need him, ask in your reply. "
                   "In your reply say what you did for the project and what's next.\n\n" + text)
        now = time.time()
        cur = self._conn().execute(
            "INSERT INTO dieter_chat_builds (chat_id, user_id, request, status, created_at, updated_at, project_id) "
            "VALUES (?, ?, ?, 'queued', ?, ?, ?)", (chat_id, user_id, request[:2500], now, now, int(project_id)))
        self.db._commit()
        self.drain(user_id)
        status = self._row(cur.lastrowid)["status"]
        say = {"starting": "Saved. Claude's starting on it now.",
               "queued": "Saved. Claude's on this project or busy elsewhere; this goes next, as soon as there's room.",
               }.get(status, "Saved. I couldn't start Claude just now; it picks it up at its next scheduled run.")
        return {"started": status == "starting", "queued": status == "queued", "say": say, "chat_id": chat_id,
                "build_id": cur.lastrowid}

    def drain(self, user_id):
        """Start queued project builds, oldest first, while fewer than MAX_RUNNING are going and none is already
        working the same project (it would be two on one branch). Called when an answer arrives and when a build ends."""
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(user_id)
        try:
            # report builds by priority (high first), then oldest; project builds by age
            queued = self._conn().execute("SELECT * FROM dieter_chat_builds WHERE user_id = ? AND status = 'queued' "
                                          "ORDER BY rank, id", (user_id,)).fetchall()
            for row in (dict(r) for r in queued):
                going = self.running(user_id)
                if len(going) >= MAX_RUNNING:
                    break
                rows = [self._row(b["id"]) for b in going]
                if row["project_id"] and any(b.get("project_id") == row["project_id"] for b in rows):
                    continue
                if any(b["chat_id"] == row["chat_id"] for b in rows):
                    continue
                area = str(row.get("area") or "").strip().lower()
                if row["report_id"] and area and any(str(b.get("area") or "").strip().lower() == area
                                                     for b in rows if b.get("report_id")):
                    continue
                if row["project_id"]:
                    work, _ = self.continue_work("project", row["project_id"], row["request"])
                else:
                    work, _ = self.continue_work("chat", row["chat_id"], row["request"])
                self._set(row["id"], work_id=work["id"] if work else None, status="starting", created_at=time.time())
                try:
                    self.dispatch(row["id"])
                except Exception:
                    self._set(row["id"], status="failed")
        finally:
            reset_current_user_id(token)

    # --- Chaining: a merged step starts the report's next one (docs/answer_restarts_plan.md, step 5) ---

    CHAIN_PER_DAY = 6

    def chain_sweep(self, user_id, next_step):
        """Look at finished report builds whose pull request has gone in. next_step(report_id) starts that report's
        next step (queued like any build) and returns the new build or None. A merged pull request chains once; a
        closed one, a failed build or a build with no pull request never does. A report that has started 6 chained
        builds in a day stops (it shows as paused). Returns how many it started."""
        from database import reset_current_user_id, set_current_user_id

        token = set_current_user_id(user_id)
        started = 0
        try:
            rows = self._conn().execute(
                "SELECT * FROM dieter_chat_builds WHERE user_id = ? AND report_id IS NOT NULL AND status = 'replied' "
                "AND chain_done = 0 AND pull_request IS NOT NULL AND updated_at > ? ORDER BY id",
                (user_id, time.time() - 3 * 86400)).fetchall()
            for build in (dict(r) for r in rows):
                state = self._pr_for_build(build)
                if state == "open" or state is None:
                    continue  # not decided yet
                self._set(build["id"], chain_done=1)
                if state != "merged":
                    continue
                if self.chain_paused(build["report_id"]):
                    continue
                try:
                    if next_step(build["report_id"]):
                        started += 1
                except Exception as exc:
                    try:
                        from core import errors

                        errors.record("chain next step", exc)
                    except Exception:
                        pass
        finally:
            reset_current_user_id(token)
        return started

    def _pr_for_build(self, build):
        try:
            return self.pr_state({"pull_request": build["pull_request"], "branch": ""})
        except Exception:
            return None

    def chain_paused(self, report_id):
        """True once this report has had CHAIN_PER_DAY chained builds in the last day."""
        row = self._conn().execute("SELECT count(*) AS n FROM dieter_chat_builds WHERE report_id = ? AND chained = 1 "
                                   "AND created_at > ?", (int(report_id), time.time() - 86400)).fetchone()
        return row["n"] >= self.CHAIN_PER_DAY

    def active(self, chat_id):
        rows = self._conn().execute(
            "SELECT id, status, pull_request, run_url, created_at FROM dieter_chat_builds WHERE chat_id = ? AND "
            "status IN ('starting', 'working') AND created_at > ? ORDER BY id", (int(chat_id), time.time() - STALE_SECONDS))
        return [dict(r) for r in rows.fetchall()]

    def running(self, user_id):
        """Every build of his still going, newest first, with its conversation's title (the Now screen)."""
        rows = self._conn().execute(
            "SELECT b.id, b.chat_id, b.status, b.pull_request, b.run_url, b.created_at, b.request, b.progress, c.title "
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
            project = self._project_data(build["project_id"]) if build.get("project_id") else None
        finally:
            reset_current_user_id(token)
        work = self._work(build["work_id"]) if build.get("work_id") else None
        data = {"instructions": FOLLOW_UP_NOTE, "build_id": build["id"], "request": build["request"], "chat_title": chat["title"],
                "conversation": [{"role": m["role"], "text": m["text"]} for m in messages[-CONTEXT_MESSAGES:]],
                "earlier_builds": [dict(r) for r in earlier]}
        if project:
            data["project"] = project
        if work:  # continue this branch and pull request
            data["work"] = {"branch": work["branch"], "pull_request": work["pull_request"], "notes": work["notes"],
                            "continue": True}
        else:  # new work; the last piece (merged or not) says what "it" refers to
            origin, origin_id = ("project", build["project_id"]) if build.get("project_id") else ("chat", build["chat_id"])
            row = self._conn().execute(
                "SELECT branch, pull_request, state, notes FROM dieter_build_work WHERE origin = ? AND "
                "origin_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (origin, origin_id, build["user_id"])).fetchone()
            if row:
                data["last_work"] = dict(row)
        return data

    def _project_data(self, project_id):
        """The project as Claude reads it: what it is, its open actions and latest notes (his user must be current)."""
        row = self.db.get_project_by_id(int(project_id))
        if not row:
            return None
        project = dict(row)
        notes = sorted((dict(n) for n in self.db.get_notes(project["id"])),
                       key=lambda n: (str(n.get("created_at") or ""), n.get("id") or 0), reverse=True)[:8]
        return {"id": project["id"], "name": project.get("name"), "description": str(project.get("description") or "")[:1500],
                "open_actions": [str(dict(a).get("action") or "")[:300]
                                 for a in self.db.get_open_recommended_actions(project["id"])][:15],
                "latest_notes": [str(n.get("content") or "")[:800] for n in notes]}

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
            origin, origin_id = ("project", build["project_id"]) if build.get("project_id") else ("chat", build["chat_id"])
            cur = conn.execute("INSERT INTO dieter_build_work (user_id, origin, origin_id, branch, pull_request, notes, "
                               "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (build["user_id"], origin, origin_id, branch, pull_request, notes, now, now))
            work_id = cur.lastrowid
            conn.execute("UPDATE dieter_chat_builds SET work_id = ? WHERE id = ?", (work_id, build["id"]))
        self.db._commit()
        self._refresh(self._work(work_id))

    def add_progress(self, build_id, line):
        """One short line on what Claude is deciding (docs/build_followups_plan.md, part 3). Keeps the last 30, at
        most one every 5 seconds. Returns whether it was kept."""
        line = " ".join(str(line or "").split())[:200]
        build = self._row(build_id)
        if not line or not build:
            return False
        try:
            lines = json.loads(build.get("progress") or "[]")
        except ValueError:
            lines = []
        now = time.time()
        if lines and now - lines[-1]["at"] < PROGRESS_GAP:
            return False
        lines.append({"at": now, "line": line})
        self._set(build_id, progress=json.dumps(lines[-PROGRESS_KEEP:]))
        return True

    def update(self, build_id, status="", reply="", pull_request=None, run_url="", title="", what="",
               post_ready=None, branch="", notes="", progress=""):
        """The workflow calling back: progress, or its reply (added to the conversation as Dieter's). A pull request
        whose tests passed goes in his For you list (post_ready(user_id, number, title, what))."""
        build = self._row(build_id)
        if not build:
            return None
        if progress and build["status"] in ("starting", "working"):
            self.add_progress(build_id, progress)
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
        if fields.get("status") in ("replied", "failed") or status == "failed":
            try:
                self.drain(build["user_id"])  # room for a queued project build
            except Exception:
                pass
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
