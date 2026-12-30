"""The work board (docs/work_board_plan.md): every active project as a panel, with where it stands, its next action
and who it's waiting on, so the kitchen screen prompts him to continue and Claude's scheduled sessions know what
to pick up.

Built from Assistant's projects (database.py: projects, notes, recommended_actions) plus two additive tables:
- assistant_board: per project, who it's waiting on (you / claude / nobody) and why, and the open question if
  Claude asked him one.
- assistant_claude_runs: each scheduled Claude session's report (when, what it did, what's next).

A question Claude asks goes to his For you list (core/notify) with a push; tapping it opens the project with Ask
Dieter already asking it. His answer is saved on the project as a note and the project goes back to Claude.
"""

import hashlib
import json
import time
from urllib.parse import quote

from core.connector.tools import whole_minutes
from core.notify.store import generic_handoff
from database import get_current_user_id

WAITING = {"you": "Waiting on you", "claude": "Claude's on it", "nobody": "Ready to pick up"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS assistant_board (
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    waiting_on TEXT DEFAULT 'nobody',
    waiting_note TEXT DEFAULT '',
    question TEXT DEFAULT '',
    updated_at REAL,
    minutes INTEGER,
    execution_requirements_json TEXT DEFAULT '[]',
    question_action_label TEXT DEFAULT '',
    question_destination_url TEXT DEFAULT '',
    PRIMARY KEY (user_id, project_id)
);
CREATE TABLE IF NOT EXISTS assistant_claude_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    at REAL,
    summary TEXT DEFAULT '',
    project_id INTEGER
);
CREATE TABLE IF NOT EXISTS assistant_claude_sessions (
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    started_at REAL,
    PRIMARY KEY (user_id, project_id)
);
"""

SESSION_MAX_AGE = 3 * 3600  # a session that never said it finished stops showing as running after this


class Invalid(ValueError):
    pass


class Board:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        """The connection, with the tables made on first use (after the live database is restored, not before)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            if "minutes" not in {r[1] for r in conn.execute("PRAGMA table_info(assistant_board)")}:
                conn.execute("ALTER TABLE assistant_board ADD COLUMN minutes INTEGER")  # older tables
            columns = {r[1] for r in conn.execute("PRAGMA table_info(assistant_board)")}
            for name, declaration in (("execution_requirements_json", "TEXT DEFAULT '[]'"),
                                      ("question_action_label", "TEXT DEFAULT ''"),
                                      ("question_destination_url", "TEXT DEFAULT ''")):
                if name not in columns:
                    conn.execute(f"ALTER TABLE assistant_board ADD COLUMN {name} {declaration}")
            self.db._commit()
            self._ready = True
        return conn

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first.")
        return user

    def _project(self, project_id):
        """One of his projects (get_project_by_id only finds his own, or ones shared with him)."""
        try:
            project = self.db.get_project_by_id(int(project_id))
        except (TypeError, ValueError):
            project = None
        if not project:
            raise Invalid(f"There's no project {project_id}.")
        return dict(project)

    def state(self, project_id):
        row = self._conn().execute("SELECT * FROM assistant_board WHERE user_id = ? AND project_id = ?",
                                        (self._user(), project_id)).fetchone()
        return dict(row) if row else {"waiting_on": "nobody", "waiting_note": "", "question": "", "updated_at": None}

    def set_waiting(self, project_id, waiting_on, note="", question="", minutes=None):
        project = self._project(project_id)
        if waiting_on not in WAITING:
            raise Invalid("waiting_on is you, claude or nobody.")
        conn = self._conn()
        conn.execute(
            "INSERT INTO assistant_board (user_id, project_id, waiting_on, waiting_note, question, updated_at, minutes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, project_id) DO UPDATE SET waiting_on = excluded.waiting_on, "
            "waiting_note = excluded.waiting_note, question = excluded.question, updated_at = excluded.updated_at, "
            "minutes = excluded.minutes",
            (self._user(), project["id"], waiting_on, " ".join(str(note or "").split())[:300],
             " ".join(str(question or "").split())[:500], time.time(), whole_minutes(minutes)))
        self.db._commit()
        if waiting_on != "you":
            self._close_questions(project["id"])  # no longer waiting on him: his open question about it goes too
        return project

    def set_execution_requirements(self, project_id, requirements=()):
        """Record worker capabilities needed by the project's next action."""
        project = self._project(project_id)
        allowed = {"pc_repo", "dieter_connector", "needs_gpu"}
        requirements = sorted(set(requirements or ()))
        if any(r not in allowed for r in requirements):
            raise Invalid("requirements can contain pc_repo, dieter_connector, and needs_gpu.")
        conn = self._conn()
        conn.execute(
            "INSERT INTO assistant_board (user_id, project_id, execution_requirements_json, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(user_id, project_id) DO UPDATE SET "
            "execution_requirements_json = excluded.execution_requirements_json, updated_at = excluded.updated_at",
            (self._user(), project["id"], json.dumps(requirements), time.time()))
        self.db._commit()
        return requirements

    def _close_questions(self, project_id, notify=None):
        """Take the project's question off For you and Now, however it stopped waiting on him (his answer, a build,
        a logged session). Never raises: a missing notification store mustn't stop the board."""
        notify = notify or getattr(self, "_notify", None)
        if notify is None:
            try:
                from core.notify import routes as notify_routes
                notify = notify_routes.store()
            except Exception:
                return
        try:
            notify.done_prefix(self._user(), "ask:%s:" % project_id)
        except Exception as exc:
            print(f"Warning: couldn't close project {project_id}'s question: {exc!r}")

    def ask(self, notify, project_id, question, minutes=None):
        """Claude needs him: the project waits on him, and the question goes to For you with a push."""
        question = " ".join(str(question or "").split())[:500]
        if not question:
            raise Invalid("What's the question?")
        if generic_handoff(question):
            return self._project(project_id)
        self._notify = notify  # the same store closes it when the project stops waiting on him
        project = self.set_waiting(project_id, "you", f"A question from Claude", question, minutes)
        key = "ask:%s:%s" % (project["id"], hashlib.sha1(question.encode()).hexdigest()[:10])
        notify.post(self._user(), "assistant", key, f"{project['name']}: {question}"[:200],
                    url=f"/projects/{project['id']}?dieter_asks={quote(question)}", kind="question", push=True,
                    body="Claude is waiting on this. Tap to answer.")
        return project

    def handoff(self, notify, project_id, action, minutes=None):
        """Claude reached a next step only he can do: stop automation and put the action in For you."""
        action = " ".join(str(action or "").split())[:300]
        if not action:
            raise Invalid("What's his next step?")
        if generic_handoff(action):
            return self._project(project_id)
        self._notify = notify
        project = self.set_waiting(project_id, "you", action, minutes=minutes)
        key = "project-action:%s:%s" % (project["id"], hashlib.sha1(action.encode()).hexdigest()[:10])
        notify.done_prefix(self._user(), "project-action:%s:" % project["id"], keep_key=key, keep_reviews=True)
        notify.post(self._user(), "assistant", key, f"{project['name']}: {action}"[:200],
                    url=f"/projects/{project['id']}", kind="project-action", push=True,
                    body="This project is waiting for you. Tap to open it.", minutes=minutes)
        return project

    def answer(self, notify, project_id, answer, start=None):
        """His answer: a note on the project, the question closed, and the project back to Claude. start(project, asked,
        answer) may start a Claude build for it (returns what happened); it's added to the project as "build"."""
        answer = " ".join(str(answer or "").split())[:2000]
        if not answer:
            raise Invalid("What did he say?")
        project = self._project(project_id)
        asked = self.state(project["id"]).get("question") or ""
        self.db.add_note(project["id"], (f"Claude asked: {asked}\nCurtis: {answer}" if asked else f"Curtis: {answer}"))
        # Every question of this project's leaves For you, not only the latest (an earlier one could be left behind).
        notify.done_prefix(self._user(), "ask:%s:" % project["id"])
        build = start(project, asked, answer) if start else None
        note = "Claude's working on it now." if build and build.get("started") else "He answered; Claude picks it up next."
        self.set_waiting(project["id"], "claude", note)
        return dict(project, build=build)

    def report(self, summary, project_id=None):
        """A scheduled Claude session says what it did (and on which project), for "Claude is on ..."."""
        summary = " ".join(str(summary or "").split())[:600]
        if not summary:
            raise Invalid("What did you do?")
        if project_id is not None:
            self._project(project_id)
        conn = self._conn()
        conn.execute("INSERT INTO assistant_claude_runs (user_id, at, summary, project_id) VALUES (?, ?, ?, ?)",
                     (self._user(), time.time(), summary, project_id))
        self.db._commit()

    def start_session(self, project_id):
        """A Claude session says it started on a project, so Now shows it as running."""
        self._project(project_id)
        self._conn().execute("INSERT OR REPLACE INTO assistant_claude_sessions (user_id, project_id, started_at) "
                             "VALUES (?, ?, ?)", (self._user(), project_id, time.time()))
        self.db._commit()

    def finish_session(self, project_id):
        self._conn().execute("DELETE FROM assistant_claude_sessions WHERE user_id = ? AND project_id = ?",
                             (self._user(), project_id))
        self.db._commit()

    def running_sessions(self):
        """Claude sessions that started and haven't finished: [{project_id, project, started_at}]."""
        rows = self._conn().execute("SELECT * FROM assistant_claude_sessions WHERE user_id = ? AND started_at > ? "
                                    "ORDER BY started_at DESC", (self._user(), time.time() - SESSION_MAX_AGE)).fetchall()
        out = []
        for r in rows:
            try:
                name = self._project(r["project_id"])["name"]
            except Invalid:
                continue
            out.append({"project_id": r["project_id"], "project": name, "started_at": r["started_at"]})
        return out

    def last_runs(self, limit=3):
        rows = self._conn().execute(
            "SELECT * FROM assistant_claude_runs WHERE user_id = ? ORDER BY at DESC LIMIT ?",
            (self._user(), limit)).fetchall()
        return [dict(r, ago=_ago(r["at"])) for r in rows]

    def open_questions(self):
        """Questions Claude asked that he hasn't answered: [{project_id, project, question, since}], oldest first."""
        out = []
        for row in self._conn().execute("SELECT * FROM assistant_board WHERE user_id = ? AND waiting_on = 'you' "
                                        "AND question != '' ORDER BY updated_at", (self._user(),)).fetchall():
            try:
                project = self._project(row["project_id"])
            except Invalid:
                continue
            if generic_handoff(row["question"]):
                continue
            out.append({"project_id": project["id"], "project": project["name"], "question": row["question"],
                        "since": row["updated_at"], "minutes": row["minutes"]})
        return out

    def panels(self):
        """Every active project as a panel, waiting-on-you first, then Claude's, then the rest."""
        from . import repos

        out = []
        repo_store = repos.Repos(self.db)
        homes = repo_store.homes()
        for project in (dict(r) for r in self.db.get_all_projects()):
            actions = [dict(a) for a in self.db.get_open_recommended_actions(project["id"])]
            notes = sorted((dict(n) for n in self.db.get_notes(project["id"])),  # newest first, ties by id
                           key=lambda n: (str(n.get("created_at") or ""), n.get("id") or 0), reverse=True)
            st = self.state(project["id"])
            out.append({
                "id": project["id"], "name": project["name"],
                "next": actions[0]["action"] if actions else "",
                "actions": actions,
                "open": len(actions),
                "latest": (notes[0].get("content") or "").strip().splitlines()[0][:240] if notes else "",
                "latest_when": str(notes[0].get("created_at") or "")[:10] if notes else "",
                "lives_in": homes.get(project["id"], repos.HOME), "away": project["id"] in homes,
                "lives_label": repos.label_for(homes.get(project["id"])),
                "last_activity": repo_store.last_activity(project["id"]) if project["id"] in homes else None,
                "waiting_on": st["waiting_on"], "waiting_label": WAITING.get(st["waiting_on"], ""),
                "waiting_note": st["waiting_note"], "question": st["question"],
                "url": (f"/projects/{project['id']}?dieter_asks={quote(st['question'])}"
                        if st["waiting_on"] == "you" and st["question"] else f"/projects/{project['id']}"),
            })
        order = {"you": 0, "claude": 1, "nobody": 2}
        return sorted(out, key=lambda p: (order.get(p["waiting_on"], 3), -p["open"]))


def _ago(at):
    minutes = int((time.time() - (at or 0)) / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"
