"""Storage for Dieter Studio: problem reports and change requests.

Reports live in app_feedback_reports (database.Database.add_app_feedback_report writes them; other apps
post there too). This store reads and updates them for the Studio pages.

Questions for Curtis (studio_questions) and each report's priority and order (studio_report_order) live in two
additive tables made on first use. Asking a question marks the report "Waiting on you"; answering the last open
one puts it back to In progress, with the answer in the report's history for the next Claude or ChatGPT run.

The old Codex pipeline kept its attempts in app_feedback_codex_runs. That table is now a read-only archive:
archive_codex_runs() copies each report's runs onto the report (codex_history_json) once, so the history
shows on the report page without any Codex code.
"""

import json
import re
import time
from datetime import datetime, timedelta

from . import briefing
from .project_access import ProjectWorkspace

STATUSES = ("open", "in_progress", "needs_session", "waiting", "watching", "ready_for_review", "done")
STATUS_LABELS = {
    "open": "New",
    "triaged": "New",
    "sent": "With Claude",  # sent as a GitHub issue, before Studio stopped doing that
    "in_progress": "In progress",
    "needs_session": "Needs a session on your laptop",
    "waiting": "Waiting on you",
    "watching": "Watching",
    "ready_for_review": "Ready to check",
    "done": "Done",
}
ACTIVE = ("open", "triaged", "sent", "in_progress", "needs_session", "waiting", "watching", "ready_for_review")
PRIORITIES = ("high", "normal", "low")
PRIORITY_LABELS = {"high": "High", "normal": "Normal", "low": "Low"}
WHO = {"claude": "Claude", "chatgpt": "ChatGPT", "curtis": "Curtis"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    question TEXT NOT NULL,
    options_json TEXT DEFAULT '[]',
    recommended TEXT DEFAULT '',
    context TEXT DEFAULT '',
    asked_by TEXT DEFAULT '',
    asked_at TEXT DEFAULT CURRENT_TIMESTAMP,
    answer TEXT DEFAULT '',
    answered_by TEXT DEFAULT '',
    answered_at TEXT,
    steps_json TEXT DEFAULT '[]',
    review_links_json TEXT DEFAULT '[]',
    recommended_why TEXT DEFAULT '',
    needs_upload INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS studio_execution_requirements (
    report_id INTEGER PRIMARY KEY,
    requirements_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_deleted_reports (
    report_id INTEGER PRIMARY KEY,
    deleted_at TEXT DEFAULT CURRENT_TIMESTAMP,
    deleted_by TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS studio_report_delete_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TRIGGER IF NOT EXISTS studio_report_hard_delete_audit
BEFORE DELETE ON app_feedback_reports
BEGIN
    INSERT INTO studio_report_delete_audit (report_id, action, actor)
    VALUES (OLD.id, 'hard_delete', 'database');
END;
CREATE TABLE IF NOT EXISTS studio_report_order (
    report_id INTEGER PRIMARY KEY,
    priority TEXT DEFAULT 'normal',
    after_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_report_lanes (
    report_id INTEGER PRIMARY KEY,
    lane TEXT NOT NULL DEFAULT '',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    source TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS studio_regressions (
    report_id INTEGER PRIMARY KEY,
    regression INTEGER DEFAULT 0,
    caused_by_report INTEGER,
    caused_by_pr INTEGER,
    fixed_by_pr INTEGER,
    note TEXT DEFAULT '',
    decided_by TEXT DEFAULT '',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_intake_metadata (
    report_id INTEGER PRIMARY KEY,
    source TEXT DEFAULT '',
    new_anyway_reason TEXT DEFAULT '',
    parallel_ok_reason TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_approval_requirements (
    report_id INTEGER NOT NULL,
    approval_class TEXT NOT NULL,
    state TEXT DEFAULT 'pending',
    question_id INTEGER,
    answer TEXT DEFAULT '',
    approved_by TEXT DEFAULT '',
    answered_at TEXT,
    PRIMARY KEY (report_id, approval_class)
);
CREATE TABLE IF NOT EXISTS studio_deferred_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    source_build_id INTEGER NOT NULL,
    action TEXT DEFAULT 'note',
    note TEXT NOT NULL,
    delivered_build_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS studio_deferred_notes_pending
ON studio_deferred_notes(report_id, delivered_build_id, id);
CREATE TABLE IF NOT EXISTS studio_pictures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    position INTEGER DEFAULT 0,
    filename TEXT DEFAULT '',
    content_type TEXT DEFAULT '',
    data BLOB NOT NULL,
    added_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_health_checks (
    check_key TEXT PRIMARY KEY,
    enabled INTEGER DEFAULT 0,
    protected_report INTEGER NOT NULL,
    last_run TEXT,
    last_ok TEXT,
    state TEXT DEFAULT 'not_run',
    failure_started TEXT,
    detail TEXT DEFAULT '',
    incident_report INTEGER,
    incident_updated_at TEXT,
    lease_until TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_health_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_key TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    evidence TEXT DEFAULT '',
    incident_report INTEGER
);
CREATE INDEX IF NOT EXISTS studio_health_runs_finished ON studio_health_runs(finished_at);
CREATE TABLE IF NOT EXISTS studio_morning_checks (
    user_id INTEGER NOT NULL,
    prompt_key TEXT NOT NULL,
    source_version TEXT NOT NULL,
    checked_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, prompt_key)
);
"""

MAX_PICTURES = 10  # per send
MAX_PICTURE_BYTES = 25 * 1024 * 1024  # the same per-file limit as Media


class Invalid(ValueError):
    pass


# ---------------------------------------------------------------- regressions (Studio #113)
# A regression is a report about something that used to work. Reports filed from this date on are checked
# automatically when Studio next looks; he can correct the flag on the report page.
REGRESSIONS_SINCE = "2026-12-07"
PHOENIX = timedelta(hours=-7)  # Arizona keeps no daylight saving: weeks start Monday, Phoenix time
REGRESSION_SEEDS = {  # report: (regression, caused_by_report, caused_by_pr, fixed_by_pr, note)
    94: (1, None, None, 256, "A later merge put back old navigation over PRs 231 and 250."),
    103: (1, 86, 246, 264, "Broke when Codex took over (stale heartbeat)."),
    106: (1, 101, 269, 281, "The notification change for #101 opened the wrong page."),
    99: (0, None, None, 260, "Not a regression: finished to-dos were never cleared before; a missing piece."),
}
_REGRESSION_WORDS = re.compile(
    r"used to (work|show|be)|worked (before|yesterday|last)|stopped (working|showing|starting|sending|loading)|"
    r"no longer|\bbroke\b|broken again|(we|you|claude) fixed this|fixed (this|it) before|is back|came back|"
    r"(?<!try )(?<!tap )(?<!ask )(?<!once )\bagain\b", re.I)
_PROBLEM_WORDS = re.compile(r"broken|doesn't work|does not work|not working|wrong|missing|fails|failing", re.I)


def looks_like_regression(text, done_ids=()):
    """(True, why) when a report reads as something that used to work. For a request an assistant passed on, only
    the "What he wants" part counts (the details often quote old breakages)."""
    text = str(text or "")
    if "## What he wants" in text:
        text = text.split("## What he wants", 1)[1].split("## How he", 1)[0]
    found = _REGRESSION_WORDS.search(text)
    if found:
        return True, f'It says "{found.group(0).strip()}".'
    if _PROBLEM_WORDS.search(text):
        for n in re.findall(r"#(\d+)", text):
            if int(n) in done_ids:
                return True, f"Something wrong with what #{n} fixed."
    return False, ""


def _week_start(day):
    return day - timedelta(days=day.weekday())


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]
STALE_DAYS = 7  # an open report nobody has touched for this long gets flagged


def _days_since(stamp, now=None):
    try:
        when = datetime.fromisoformat(str(stamp or "")[:19].replace("T", " "))
    except ValueError:
        return 0
    return max(0, ((now or datetime.utcnow()) - when).days)


def _loads(text, default):
    try:
        value = json.loads(text or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _plain_summary(text, limit=220):
    """A reply as one plain sentence or two: no markdown, cut at a word (Studio #505)."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(text or ""))
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*|__|^\s*[#>]+\s*", "", text, flags=re.M)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "…"


class StudioStore:
    def __init__(self, db):
        self.db, self._ready = db, False
        self.research_status_writer = None

    def project_workspace(self, project_id, share_id):
        """Shared copies have a separate store and never enter the report queue."""
        return ProjectWorkspace(self.db, project_id, share_id)

    def _conn(self):
        """The connection, with Studio's own tables made on first use (after the live database is restored)."""
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            columns = {r[1] for r in conn.execute("PRAGMA table_info(studio_questions)")}
            if "action_label" not in columns:
                conn.execute("ALTER TABLE studio_questions ADD COLUMN action_label TEXT DEFAULT ''")
            if "destination_url" not in columns:
                conn.execute("ALTER TABLE studio_questions ADD COLUMN destination_url TEXT DEFAULT ''")
            if "answered_by" not in columns:
                conn.execute("ALTER TABLE studio_questions ADD COLUMN answered_by TEXT DEFAULT ''")
            for name, declaration in {
                "steps_json": "TEXT DEFAULT '[]'", "review_links_json": "TEXT DEFAULT '[]'",
                "recommended_why": "TEXT DEFAULT ''", "needs_upload": "INTEGER DEFAULT 0",
            }.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE studio_questions ADD COLUMN {name} {declaration}")
            # Studio #217: who set a report's lane. "curtis" is his picker; "auto" is Dieter's own pick.
            if "source" not in {r[1] for r in conn.execute("PRAGMA table_info(studio_report_lanes)")}:
                conn.execute("ALTER TABLE studio_report_lanes ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            # Report #123 is local-model work and must wait for the separate GPU worker.
            conn.execute(
                "INSERT INTO studio_execution_requirements (report_id, requirements_json, updated_at) "
                "SELECT 123, '[\"needs_gpu\"]', CURRENT_TIMESTAMP FROM app_feedback_reports WHERE id = 123 "
                "ON CONFLICT(report_id) DO UPDATE SET requirements_json = '[\"needs_gpu\"]', "
                "updated_at = CURRENT_TIMESTAMP")
            self.db._commit()
            self._ready = True
        return conn

    def _commit(self):
        self.db._commit()

    # ------------------------------------------------------------ reading

    def settle_waiting(self):
        """Waiting on you only while a report has an open question for him: any Waiting report without one goes back
        to In progress. A build explicitly marks work that needs his laptop as needs_session instead."""
        rows = self._conn().execute(
            "SELECT id FROM app_feedback_reports WHERE status = 'waiting' AND id NOT IN "
            "(SELECT report_id FROM studio_questions WHERE answered_at IS NULL)").fetchall()
        for row in rows:
            self.set_status(row["id"], "in_progress", "No open question for Curtis, so back to In progress.")
        return len(rows)

    def reports(self, which="active"):
        self.settle_waiting()
        sql = "SELECT * FROM app_feedback_reports WHERE "
        params = ()
        if which == "deleted":
            sql += "id IN (SELECT report_id FROM studio_deleted_reports)"
        else:
            sql += "id NOT IN (SELECT report_id FROM studio_deleted_reports)"
        if which == "active":
            sql += f" AND COALESCE(status, 'open') IN ({','.join('?' * len(ACTIVE))})"
            params = ACTIVE
        elif which == "done":
            sql += " AND status = 'done'"
        sql += " ORDER BY created_at DESC, id DESC LIMIT 200"
        rows = self._conn().execute(sql, params).fetchall()
        order, questions, done = self._order_map(), self._open_question_counts(), self._done_ids()
        shaped = [self._shape(row, order, questions, done) for row in rows]
        # High priority first; within a priority, ones that can go ahead before ones waiting on another report, and
        # ones waiting on him (to answer or check) first. Newest first after that (the query's order).
        rank = {p: i for i, p in enumerate(PRIORITIES)}
        shaped.sort(key=lambda r: (rank.get(r["priority"], 1), bool(r["blocked_by"]),
                                   0 if r["status"] in ("waiting", "ready_for_review") else 1))
        return shaped

    def report(self, report_id):
        self.settle_waiting()
        row = self._conn().execute("SELECT * FROM app_feedback_reports WHERE id = ? AND id NOT IN "
                                   "(SELECT report_id FROM studio_deleted_reports)", (report_id,)).fetchone()
        return self._shape(row, self._order_map(), self._open_question_counts(), self._done_ids()) if row else None

    def build_stops(self, report_id, user_id):
        """Earlier databases may not have initialized the chat build service yet."""
        conn = self._conn()
        if "stopped_at" not in {r[1] for r in conn.execute("PRAGMA table_info(dieter_chat_builds)")}:
            return []
        return [dict(row) for row in conn.execute(
            "SELECT id AS build_id, stopped_at, stop_source, stopped_by FROM dieter_chat_builds "
            "WHERE report_id=? AND user_id=? AND stopped_at IS NOT NULL ORDER BY stopped_at DESC LIMIT 20",
            (report_id, user_id))]

    def _order_map(self):
        return {r["report_id"]: {"priority": r["priority"] if r["priority"] in PRIORITIES else "normal",
                                 "after": [int(n) for n in _loads(r["after_json"], []) if str(n).isdigit()]}
                for r in self._conn().execute("SELECT * FROM studio_report_order")}

    def _open_question_counts(self):
        return {r["report_id"]: r["n"] for r in self._conn().execute(
            "SELECT report_id, count(*) AS n FROM studio_questions WHERE answered_at IS NULL GROUP BY 1")}

    def _done_ids(self, include_watching=False):
        """Reports that are finished. For ordering ("after", blocked_by) only Done counts, the same rule the build
        picker uses (builds._report_done): a Watching report is still waiting on something, so what comes after it
        waits too (Studio #219, review 65 of PR #584). Regression spotting still counts Watching as shipped."""
        statuses = "('done', 'watching')" if include_watching else "('done')"
        return {r[0] for r in self._conn().execute(f"SELECT id FROM app_feedback_reports WHERE status IN {statuses} "
            "AND id NOT IN (SELECT report_id FROM studio_deleted_reports)")}

    def counts(self):
        rows = self._conn().execute("SELECT COALESCE(status, 'open') AS status, count(*) AS n FROM app_feedback_reports "
            "WHERE id NOT IN (SELECT report_id FROM studio_deleted_reports) GROUP BY 1")
        counts = {"active": 0, "done": 0}
        for row in rows:
            counts["done" if row["status"] == "done" else "active"] += row["n"]
        return counts

    def summary(self):
        """For the Today page: fixes waiting to be checked, open reports, the oldest one's age, and stale ones."""
        active = self.reports("active")
        to_check = [r for r in active if r["status"] == "ready_for_review"]
        waiting = [r for r in active if r["status"] not in ("ready_for_review", "waiting")]
        return {"to_check": len(to_check), "open": len(waiting),
                "oldest_days": max((r["age_days"] for r in waiting), default=0),
                "stale": sum(1 for r in waiting if r["stale"]),
                "waiting_on_you": sum(1 for r in active if r["status"] == "waiting"),
                "questions": len(self.open_questions())}

    def morning_ready(self, user_id):
        morning = self.morning_review(user_id)
        return {"ready": bool(morning["decisions"] or morning["items"] or morning["lab_count"]),
                "lab_runs": morning["lab_count"],
                "decisions": len(morning["decisions"]), "changes": len(morning["items"])}

    def morning_review(self, user_id, now=None):
        """Plain data for Studio's short morning review; rendering never makes network calls."""
        now = float(now if now is not None else time.time())
        conn = self._conn()
        decisions = [{"title": q["report_title"], "detail": q["question"],
                      "url": f"/apps/issues/questions#{q['id']}"} for q in self.open_questions()]
        for report in self.reports("active"):
            if report["status"] == "waiting" and not report["open_questions"]:
                decisions.append({"title": report["title"], "detail": "This report is blocked and needs attention.",
                                  "url": f"/apps/issues/{report['id']}"})
            elif report["status"] == "ready_for_review":
                decisions.append({"title": report["title"], "detail": "Ready for you to look over.",
                                  "url": f"/apps/issues/{report['id']}"})
        try:
            rows = conn.execute(
                "SELECT b.*,f.title AS report_title,f.area AS report_area FROM dieter_chat_builds b "
                "LEFT JOIN app_feedback_reports f ON f.id=b.report_id "
                "WHERE b.user_id=? AND b.updated_at>=? AND b.status IN ('done','replied','merged','failed') ORDER BY b.updated_at DESC",
                (int(user_id), now - 86400)).fetchall()
        except Exception:
            rows = []
        items = self._morning_items(conn, [dict(row) for row in rows])
        labs = briefing.lab_results(conn, user_id, now) if self._table(conn, "lab_runs") else []
        lab_count = sum(run["recent"] for run in labs)
        highlights = [item for item in items if item["highlight"]]
        routine = [item for item in items if not item["highlight"]]
        order = ("Kitchen", "Trainer", "Academy", "Assistant", "Studio / Security")
        groups = [{"name": name, "items": [item for item in highlights if item["group"] == name]}
                  for name in order if any(item["group"] == name for item in highlights)]
        checked = {r["prompt_key"]: r["source_version"] for r in conn.execute(
            "SELECT prompt_key,source_version FROM studio_morning_checks WHERE user_id=?", (int(user_id),))}
        checkins = []
        seen = set()
        for item in highlights:
            key = item["group"].lower().replace(" / ", "-").replace(" ", "-")
            if key in seen or checked.get(key) == item["version"]:
                continue
            seen.add(key)
            checkins.append({"key": key, "version": item["version"], "title": f"Check {item['group']}",
                             "detail": item["title"], "url": item["live_url"] or item["url"]})
        active_builds = conn.execute("SELECT count(*) FROM dieter_chat_builds WHERE user_id=? AND status IN ('queued','starting','working')", (int(user_id),)).fetchone()[0] if self._table(conn, "dieter_chat_builds") else 0
        pulse = [{"value": "Clear" if not decisions else len(decisions), "label": "decisions"},
                 {"value": len(items), "label": "overnight"},
                 {"value": active_builds, "label": "build queue"},
                 {"value": lab_count, "label": "Lab runs (48h)"}]
        return {"labs": labs, "lab_count": lab_count, "routine": routine, "highlights": highlights,
                "decisions": decisions, "items": items, "groups": groups, "checkins": checkins, "pulse": pulse,
                "in_flight": self._morning_in_flight(conn, user_id), "learn": self._morning_learn(conn, user_id)}

    def _morning_in_flight(self, conn, user_id):
        """Builds running or waiting now, named by their report or project (Studio #505)."""
        if not self._table(conn, "dieter_chat_builds"):
            return []
        rows = conn.execute(
            "SELECT b.*,f.title AS report_title FROM dieter_chat_builds b LEFT JOIN app_feedback_reports f "
            "ON f.id=b.report_id WHERE b.user_id=? AND b.status IN ('queued','starting','working') "
            "ORDER BY b.status='queued', b.created_at", (int(user_id),)).fetchall()
        rows = [dict(r) for r in rows]
        names = {}
        projects = sorted({r["project_id"] for r in rows if r.get("project_id")})
        if projects and self._table(conn, "projects"):
            marks = ",".join("?" * len(projects))
            names = {r[0]: r[1] for r in conn.execute(f"SELECT id,name FROM projects WHERE id IN ({marks})", projects)}
        items = []
        for row in rows:
            name = row.get("report_title") or names.get(row.get("project_id")) or \
                (f"Project #{row['project_id']}" if row.get("project_id") else "Coding work")
            waiting = row["status"] == "queued"
            blocked = _plain_summary(row.get("blocked_on") or "", limit=120)
            items.append({"title": name, "state": "Waiting its turn" if waiting else "Building now",
                          "tone": None if waiting else "info",
                          "detail": blocked or _plain_summary(row.get("progress") or "", limit=160),
                          "url": f"/apps/issues/{row['report_id']}" if row.get("report_id") else
                                 f"/projects/{int(row['project_id'])}" if row.get("project_id") else "/apps/issues/now"})
        return items

    def _morning_learn(self, conn, user_id):
        """Academy work he could pick up: active campaigns and self-paced lessons (Studio #505)."""
        items = []
        if self._table(conn, "academy_campaigns"):
            for row in conn.execute("SELECT id,title,summary FROM academy_campaigns WHERE user_id=? "
                                    "AND status NOT IN ('archived','done','complete','completed') ORDER BY id DESC LIMIT 4",
                                    (int(user_id),)):
                items.append({"title": row["title"],
                              "detail": _plain_summary(row["summary"] or "", limit=160) or "Academy campaign",
                              "url": f"/academy/{int(row['id'])}"})
        try:
            from core.notify.store import clean_url, optional_learning
            for row in self.db.get_scheduler_items(status="open", limit=100):
                task = dict(row)
                if task.get("user_id") == int(user_id) and optional_learning(task) and len(items) < 8:
                    items.append({"title": task["title"], "detail": "Self-paced lesson",
                                  "url": clean_url(task.get("url")) or "/academy"})
        except Exception:
            pass
        return items

    @staticmethod
    def _table(conn, name):
        return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())

    # Lines Dieter posts while a build waits or starts. They say nothing about what the run came to.
    _STATUS_LINES = ("Claude and Codex are working in parallel", "This one needs something Claude in the cloud",
                     "Waiting its turn", "Codex didn't finish this one")

    def _morning_items(self, conn, rows):
        """One card per report or project: its latest run, with how many runs it had (Studio #505)."""
        latest, runs = {}, {}
        for row in rows:  # newest first
            key = (("report", row["report_id"]) if row.get("report_id") else
                   ("project", row["project_id"]) if row.get("project_id") else ("build", row["id"]))
            runs[key] = runs.get(key, 0) + 1
            latest.setdefault(key, row)
        names = {}
        projects = [k[1] for k in latest if k[0] == "project"]
        if projects and self._table(conn, "projects"):
            marks = ",".join("?" * len(projects))
            names = {r[0]: r[1] for r in conn.execute(f"SELECT id,name FROM projects WHERE id IN ({marks})", projects)}
        items = []
        for key, row in latest.items():
            if key[0] == "project":
                row["project_name"] = names.get(key[1]) or f"Project #{key[1]}"
            row["summary"] = self._run_summary(conn, row)
            row["runs"] = runs[key]
            items.append(self._morning_item(row))
        # What needs him first, then what didn't finish, then what shipped. Newest first within each.
        return sorted(items, key=lambda item: item["rank"])

    def _run_summary(self, conn, row):
        """What the run came to, in plain words: its outcome, else its latest reply. Never the request."""
        text = str(row.get("outcome") or "").strip()
        if len(text) < 20 and row.get("chat_id") and self._table(conn, "dieter_chat_messages"):
            try:
                replies = conn.execute(
                    "SELECT text FROM dieter_chat_messages WHERE chat_id=? AND role='assistant' AND COALESCE(private,0)=0 "
                    "AND COALESCE(at,0)>=? ORDER BY id DESC LIMIT 5",
                    (row["chat_id"], float(row.get("created_at") or 0) - 5)).fetchall()
            except Exception:
                replies = []
            for (reply,) in replies:
                reply = str(reply or "").strip()
                if reply and not reply.startswith(self._STATUS_LINES):
                    text = reply
                    break
        if not text or text == "checked":
            return "This run didn't finish." if row.get("status") == "failed" else ""
        return _plain_summary(text, limit=600)

    @staticmethod
    def _morning_item(row):
        area = str(row.get("report_area") or row.get("area") or "")
        low = area.lower()
        group = "Kitchen" if "kitchen" in low or "recipe" in low else "Trainer" if "trainer" in low else "Academy" if "academy" in low else "Studio / Security" if any(x in low for x in ("studio", "build", "security", "connector")) else "Assistant"
        title = row.get("report_title") or row.get("project_name") or "Coding update"
        summary = row.get("summary", _plain_summary(row.get("outcome") or "", limit=600))
        if summary == "Finished without a written summary.":
            summary = ""
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", summary) if x]
        question = next((x for x in reversed(sentences) if x.endswith("?")), "")
        status, pr_state = row.get("status"), str(row.get("github_pr_state") or "")
        if status == "failed":
            state, tone, rank = "Didn't finish", "warn", 1
        elif question or row.get("question"):
            state, tone, rank = "Needs your answer", "accent", 0
        elif pr_state == "merged" or status == "merged":
            state, tone, rank = "Merged", "ok", 2
        elif row.get("pull_request") and pr_state != "closed":
            state, tone, rank = "Pull request open", "info", 3
        else:
            state, tone, rank = "Replied", None, 4
        # The first sentence is the news; the question, or the next sentence or two, is what it means.
        headline = _plain_summary(sentences[0] if sentences else summary, limit=160)
        rest = [x for x in sentences[1:] if x != question]
        detail = ("Asks: " + _plain_summary(question, limit=200)) if question and question != sentences[0] else \
            _plain_summary(" ".join(rest), limit=200)
        runs = int(row.get("runs") or 1)
        pr = row.get("pull_request")
        live = {"Kitchen": "/apps/recipes", "Trainer": "/apps/trainer", "Academy": "/academy", "Studio / Security": "/apps/issues/now", "Assistant": "/apps/assistant"}[group]
        if row.get("project_id") and not row.get("report_id"):
            live = f"/projects/{int(row['project_id'])}"
        internal = re.search(r"\b(retry|retries|plumbing|internal|ci|refactor|maintenance|worker|queue|dependencies)\b",
                             title, re.I)
        milestone = re.search(r"\b(milestone|launched|released|phase \d+)\b", title + " " + summary, re.I)
        highlight = (rank in (0, 3) or (pr and pr_state in ("open", "draft")) or
                     (status != "failed" and bool(milestone or
                      (summary and not internal and (group != "Studio / Security" or "can now" in summary)))))
        return {"highlight": bool(highlight), "group": group, "title": title, "state": state, "tone": tone, "rank": rank,
                "headline": headline, "detail": detail,
                "runs": f"{runs} runs in the last day" if runs > 1 else "",
                # A project run's pull request can be in the project's own repository, so link the project instead.
                "url": f"https://github.com/DrEaston/agent_assistant/pull/{pr}" if pr and row.get("report_id") else
                       f"/apps/issues/{row['report_id']}" if row.get("report_id") else live,
                "live_url": live, "version": str(int(float(row.get("updated_at") or 0)))}

    def check_morning_prompt(self, user_id, key, version):
        key, version = _clean(key, 80), _clean(version, 80)
        if not key or not version:
            raise Invalid("That check-in is no longer available.")
        self._conn().execute("INSERT INTO studio_morning_checks(user_id,prompt_key,source_version,checked_at) "
                             "VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(user_id,prompt_key) DO UPDATE SET "
                             "source_version=excluded.source_version,checked_at=CURRENT_TIMESTAMP",
                             (int(user_id), key, version))
        self._commit()

    def _shape(self, row, order=None, questions=None, done=()):
        report = dict(row)
        status = report.get("status") or "open"
        report["status"] = status
        report["status_label"] = STATUS_LABELS.get(status, status.replace("_", " ").title())
        report["history"] = _loads(report.get("audit_action_history_json"), [])
        # Keep the original audit events intact. Only a worker reply tied to this build can be corrected.
        replies = [event for event in report["history"] if isinstance(event, dict)
                   and event.get("action") == "claude_replied" and isinstance(event.get("details"), dict)]
        if replies and "recovery_note" in {r[1] for r in self._conn().execute("PRAGMA table_info(dieter_chat_builds)")}:
            notes = {str(r["id"]): r["recovery_note"] for r in self._conn().execute(
                "SELECT id,recovery_note FROM dieter_chat_builds WHERE report_id=? AND user_id=? AND recovery_note!=''",
                (report["id"], report.get("user_id")))}
            for event in replies:
                note = notes.get(str(event["details"].get("build_id")))
                if note:
                    event["summary"] = note
        report["codex_history"] = _loads(report.get("codex_history_json"), [])
        report["old_plan"] = report.get("audit_plan") or ""
        report["created"] = str(report.get("created_at") or "")[:10]
        report["age_days"] = _days_since(report.get("created_at"))
        report["stale"] = status in ACTIVE and status not in ("ready_for_review", "waiting", "watching") and \
            _days_since(report.get("updated_at") or report.get("created_at")) >= STALE_DAYS
        placed = (order or {}).get(report["id"]) or {"priority": "normal", "after": []}
        report["priority"] = placed["priority"]
        report["priority_label"] = PRIORITY_LABELS[placed["priority"]]
        report["after"] = placed["after"]
        report["blocked_by"] = [n for n in placed["after"] if n not in done]
        report["open_questions"] = (questions or {}).get(report["id"], 0)
        requirement = self._conn().execute(
            "SELECT requirements_json FROM studio_execution_requirements WHERE report_id = ?", (report["id"],)
        ).fetchone()
        report["execution_requirements"] = _loads(requirement[0], []) if requirement else []
        lane = self._conn().execute(
            "SELECT lane FROM studio_report_lanes WHERE report_id = ?", (report["id"],)
        ).fetchone()
        report["builder_lane"] = lane[0] if lane else ""
        from core.chat import lanes
        report["builder_lane_label"] = lanes.label(report["builder_lane"]) if lane else ""
        return report

    # ------------------------------------------------------------ changes

    def set_builder_lane(self, report_id, lane):
        """Durably reserve a report for one builder lane; blank restores normal scheduling."""
        from core.chat import lanes

        lane = str(lane or "").strip()
        if lane and lane not in lanes.LANES:
            raise Invalid("Unknown builder lane.")
        conn = self._conn()
        conn.execute("SAVEPOINT assign_builder_lane")
        try:
            conn.execute(
                "INSERT INTO studio_report_lanes (report_id, lane, updated_at, source) "
                "VALUES (?, ?, CURRENT_TIMESTAMP, 'curtis') ON CONFLICT(report_id) DO UPDATE SET "
                "lane=excluded.lane, updated_at=CURRENT_TIMESTAMP, source='curtis'",
                (int(report_id), lane))
            # A queued attempt is part of the assignment. Move both records together so a
            # runner can never claim an attempt from the report's previous lane.
            builds_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dieter_chat_builds'").fetchone()
            if builds_table:
                conn.execute(
                    "UPDATE dieter_chat_builds SET builder_lane=?, updated_at=? "
                    "WHERE report_id=? AND status='queued'",
                    (lane, time.time(), int(report_id)))
            conn.execute("RELEASE SAVEPOINT assign_builder_lane")
            self._commit()
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT assign_builder_lane")
            conn.execute("RELEASE SAVEPOINT assign_builder_lane")
            raise

    def builder_lane(self, report_id):
        row = self._conn().execute(
            "SELECT lane FROM studio_report_lanes WHERE report_id = ?", (int(report_id),)).fetchone()
        return row[0] if row else ""

    def _active_build(self, report_id):
        """The report build whose immutable input must not be changed by a new note."""
        try:
            row = self._conn().execute(
                "SELECT id, status FROM dieter_chat_builds WHERE report_id = ? "
                "AND status IN ('starting', 'working') ORDER BY id DESC LIMIT 1", (int(report_id),)).fetchone()
        except Exception:
            return None  # Studio can be initialized before the additive build tables.
        return dict(row) if row else None

    def add_note(self, report_id, note, action="note"):
        """Append a report note, deferring delivery when a build already has its input snapshot."""
        note = str(note or "").strip()
        if not note:
            raise Invalid("Give a note.")
        active = self._active_build(report_id)
        self.db.append_app_feedback_report_action(report_id, action, note,
                                                   details={"build_id": active["id"]} if active else None)
        if active:
            self._conn().execute(
                "INSERT INTO studio_deferred_notes (report_id, source_build_id, action, note) VALUES (?, ?, ?, ?)",
                (int(report_id), active["id"], str(action or "note")[:60], note[:3000]))
            self._commit()
        return {"saved_for_next_build": bool(active),
                "message": "saved for the next build." if active else "saved."}

    def set_status(self, report_id, status, note="", internal_transition=False):
        if status not in STATUSES:
            raise ValueError(status)
        return self._save_status(report_id, status, note, internal_transition)

    def _save_status(self, report_id, status, note, internal_transition, *, research_token=None):
        active = None if internal_transition else self._active_build(report_id)
        if active:
            result = self.add_note(report_id, note or f"Requested {STATUS_LABELS[status]}.", "status")
            result["status_unchanged"] = True
            return result
        if research_token is not None:
            self._conn().execute("INSERT INTO studio_research_writes (report_id, token, status) VALUES (?, ?, ?)",
                                 (report_id, research_token, status))
        else:
            if self.research_status_writer:
                result = self.research_status_writer(report_id, status, note, internal_transition)
                if result is not None:
                    return result
            self._conn().execute("UPDATE app_feedback_reports SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                 (status, report_id))
        self._commit()
        self.db.append_app_feedback_report_action(report_id, "status", note or f"Marked {STATUS_LABELS[status]}.")
        return {"saved_for_next_build": False, "message": "saved.", "status_unchanged": False}

    def save_intake_metadata(self, report_id, source="", new_anyway_reason="", parallel_ok_reason=""):
        self._conn().execute(
            "INSERT OR REPLACE INTO studio_intake_metadata "
            "(report_id, source, new_anyway_reason, parallel_ok_reason) VALUES (?, ?, ?, ?)",
            (int(report_id), _clean(source, 40), _clean(new_anyway_reason, 500),
             _clean(parallel_ok_reason, 500)))
        self._commit()

    def require_approvals(self, report_id, classes, asked_by="", expense_proposal=None):
        """Record sensitive-work gates and create one reusable question for each class."""
        labels = {
            "money": ("Approve this specific incremental expense?",
                      ["No, continue without spending", "Yes, approve this expense"]),
            "delete": ("May this work delete data?", ["Yes, approve deletion", "No, keep the data"]),
            "looks": ("May this work change how the page looks?", ["Yes, approve the appearance change",
                                                                     "No, keep its current appearance"]),
        }
        saved = []
        for approval_class in classes:
            row = self._conn().execute(
                "SELECT * FROM studio_approval_requirements WHERE report_id = ? AND approval_class = ?",
                (int(report_id), approval_class)).fetchone()
            if row:
                saved.append(dict(row))
                continue
            question, options = labels[approval_class]
            context = "This approval must come from Curtis before a build can start."
            recommended = options[0]
            if approval_class == "money":
                proposal = expense_proposal or {}
                context = (f"Purpose: {proposal.get('purpose', '')}. Maximum: {proposal.get('amount', '')} "
                           f"{proposal.get('currency', '')}. Cost: {proposal.get('cadence', '')}. "
                           f"Alternatives: {proposal.get('alternatives', '')}. "
                           f"Why necessary: {proposal.get('necessity', '')}. A denial still permits no-cost work.")
                recommended = ""
            self._conn().execute(
                "INSERT INTO studio_approval_requirements (report_id, approval_class) VALUES (?, ?)",
                (int(report_id), approval_class))
            self._commit()
            q = self.ask(report_id, question, options, recommended, context, asked_by)
            self._conn().execute(
                "UPDATE studio_approval_requirements SET question_id = ? WHERE report_id = ? AND approval_class = ?",
                (q["id"], int(report_id), approval_class))
            self._commit()
            saved.append({"report_id": int(report_id), "approval_class": approval_class,
                          "state": "pending", "question_id": q["id"]})
        return saved

    def pending_approvals(self, report_id):
        return [dict(r) for r in self._conn().execute(
            "SELECT * FROM studio_approval_requirements WHERE report_id = ? AND state != 'approved' "
            "ORDER BY approval_class", (int(report_id),))]

    def add_pictures(self, report_id, files):
        """Keep pictures on the report, in order. files: [(filename, content_type, bytes)]. Returns how many."""
        files = list(files)
        if len(files) > MAX_PICTURES:
            raise Invalid(f"Up to {MAX_PICTURES} pictures at a time.")
        conn = self._conn()
        start = conn.execute("SELECT COALESCE(MAX(position), 0) FROM studio_pictures WHERE report_id = ?",
                             (report_id,)).fetchone()[0]
        for n, (name, kind, data) in enumerate(files, start + 1):
            if not str(kind or "").startswith("image/"):
                raise Invalid(f"{name or 'That file'} isn't a picture.")
            if len(data) > MAX_PICTURE_BYTES:
                raise Invalid(f"{name or 'A picture'} is too big (the limit is {MAX_PICTURE_BYTES // 1048576} MB).")
            conn.execute("INSERT INTO studio_pictures (report_id, position, filename, content_type, data) "
                         "VALUES (?, ?, ?, ?, ?)", (report_id, n, _clean(name, 120), kind, data))
        self._commit()
        return len(files)

    def pictures(self, report_id):
        """[{id, filename, content_type, position}] in the order they were attached (no picture data)."""
        rows = self._conn().execute("SELECT id, filename, content_type, position FROM studio_pictures "
                                    "WHERE report_id = ? ORDER BY position, id", (report_id,)).fetchall()
        return [dict(r) for r in rows]

    def picture(self, report_id, picture_id):
        row = self._conn().execute("SELECT filename, content_type, data FROM studio_pictures "
                                   "WHERE report_id = ? AND id = ?", (report_id, picture_id)).fetchone()
        return dict(row) if row else None

    def delete(self, report_id, by=""):
        """Soft delete: the report and everything on it (pictures, questions, requirements, order, regression
        record) stay in the database and can be restored. Studio shows it under Deleted; who deleted it and when is
        kept (a build or script never deletes for good)."""
        self._conn().execute("INSERT OR REPLACE INTO studio_deleted_reports (report_id, deleted_by) VALUES (?, ?)",
                             (int(report_id), str(by or "")[:120]))
        self._conn().execute(
            "INSERT INTO studio_report_delete_audit (report_id, action, actor) VALUES (?, 'soft_delete', ?)",
            (int(report_id), str(by or "")[:120]),
        )
        self._commit()

    def restore(self, report_id):
        self._conn().execute("DELETE FROM studio_deleted_reports WHERE report_id = ?", (int(report_id),))
        self._commit()

    def deleted_info(self, report_id):
        row = self._conn().execute("SELECT deleted_at, deleted_by FROM studio_deleted_reports WHERE report_id = ?",
                                   (int(report_id),)).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------ priority and order

    def set_order(self, report_id, priority=None, after=None):
        """Priority (high, normal, low) and the reports this one goes after. None leaves that part as it is."""
        current = self._order_map().get(report_id) or {"priority": "normal", "after": []}
        if priority is not None and priority not in PRIORITIES:
            raise Invalid(f"priority is one of: {', '.join(PRIORITIES)}.")
        if after is not None:
            try:
                after = sorted({int(n) for n in after if int(n) != int(report_id)})
            except (TypeError, ValueError):
                raise Invalid("after is a list of report numbers, e.g. [63].")
            missing = [n for n in after if not self._conn().execute(
                "SELECT 1 FROM app_feedback_reports WHERE id = ?", (n,)).fetchone()]
            if missing:
                raise Invalid(f"There's no report {missing[0]}.")
        new = {"priority": priority or current["priority"], "after": current["after"] if after is None else after}
        if new == current and report_id in self._order_map():
            return new
        self._conn().execute(
            "INSERT INTO studio_report_order (report_id, priority, after_json, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(report_id) DO UPDATE SET priority = excluded.priority, after_json = excluded.after_json, "
            "updated_at = excluded.updated_at", (report_id, new["priority"], json.dumps(new["after"])))
        self._commit()
        bits = []
        if new["priority"] != current["priority"]:
            bits.append(f"Priority: {PRIORITY_LABELS[new['priority']]}.")
        if new["after"] != current["after"]:
            bits.append("After " + ", ".join(f"#{n}" for n in new["after"]) + "." if new["after"] else "Not after any report.")
        if bits:
            self.db.append_app_feedback_report_action(report_id, "order", " ".join(bits))
        return new

    def set_area(self, report_id, area, allowed=()):
        """Move a report to another app area (Studio #195): which builds it waits for follows its area."""
        from core.studio_areas import canonical_area

        area = canonical_area(area)
        if allowed and area not in allowed:
            raise Invalid("area is one of: " + ", ".join(allowed) + ".")
        row = self._conn().execute("SELECT area FROM app_feedback_reports WHERE id = ?", (report_id,)).fetchone()
        if not row:
            raise Invalid(f"There's no report {report_id}.")
        if (row["area"] or "") == area:
            return area
        self._conn().execute("UPDATE app_feedback_reports SET area = ? WHERE id = ?", (area, report_id))
        self._commit()
        self.db.append_app_feedback_report_action(report_id, "area", f"Area: {area} (was {row['area'] or 'none'}).")
        return area

    def merge_duplicate(self, source_id, target_id, carried, build_id=None, before_commit=None):
        """Atomically fold source into target without weakening dependency ordering."""
        source_id, target_id = int(source_id), int(target_id)
        if source_id == target_id:
            raise Invalid("A report cannot be merged into itself.")
        carried = " ".join(str(carried or "").split())[:420]
        if not carried:
            raise Invalid("The merge needs a note to carry over.")
        conn = self._conn()
        rows = {int(row["id"]): dict(row) for row in conn.execute(
            "SELECT id, status, user_id, audit_action_history_json FROM app_feedback_reports")}
        source, target = rows.get(source_id), rows.get(target_id)
        if (not source or not target or target["status"] not in ("open", "in_progress")
                or source["user_id"] != target["user_id"]):
            raise Invalid("Both reports must be active reports for the same person.")

        def history(report):
            value = _loads(report.get("audit_action_history_json"), [])
            return value if isinstance(value, list) else []

        marker = str(build_id) if build_id is not None else ""
        if source["status"] == "done" and any(
                item.get("action") == "merged_into" and
                str((item.get("details") or {}).get("target_report")) == str(target_id) and
                (not marker or str((item.get("details") or {}).get("build_id")) == marker)
                for item in history(source)):
            return True
        if source["status"] == "done":
            raise Invalid("The source report is already done.")

        order = self._order_map()
        priorities = {rid: (order.get(rid) or {}).get("priority", "normal") for rid in rows}
        graph = {rid: list((order.get(rid) or {}).get("after", [])) for rid in rows}
        graph[target_id] = sorted(set(graph[target_id] + graph[source_id]) - {source_id, target_id})
        for rid, prerequisites in graph.items():
            if source_id in prerequisites:
                graph[rid] = sorted((set(prerequisites) - {source_id}) | ({target_id} if rid != target_id else set()))

        visiting, visited = set(), set()
        def visit(rid):
            if rid in visiting:
                raise Invalid("Merging these reports would create a dependency cycle.")
            if rid in visited:
                return
            visiting.add(rid)
            for prerequisite in graph.get(rid, []):
                visit(prerequisite)
            visiting.remove(rid)
            visited.add(rid)
        for rid in graph:
            visit(rid)

        now = datetime.utcnow().isoformat(timespec="seconds")
        target_details, source_details = {"source_report": str(source_id)}, {"target_report": str(target_id)}
        if marker:
            target_details["build_id"] = source_details["build_id"] = marker
        target_history = history(target) + [{"action": "merged_report", "summary": f"From #{source_id}: {carried}",
                                             "details": target_details, "at": now}]
        source_history = history(source) + [{"action": "merged_into", "summary": f"Merged into #{target_id}.",
                                             "details": source_details, "at": now}]
        conn.execute("SAVEPOINT merge_duplicate")
        try:
            for rid, prerequisites in graph.items():
                if prerequisites != (order.get(rid) or {}).get("after", []):
                    conn.execute(
                        "INSERT INTO studio_report_order (report_id, priority, after_json, updated_at) "
                        "VALUES (?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE SET "
                        "after_json = excluded.after_json, updated_at = excluded.updated_at",
                        (rid, priorities[rid], json.dumps(prerequisites)))
            conn.execute("UPDATE app_feedback_reports SET audit_action_history_json = ?, updated_at = CURRENT_TIMESTAMP "
                         "WHERE id = ?", (json.dumps(target_history), target_id))
            conn.execute("UPDATE app_feedback_reports SET status = 'done', audit_action_history_json = ?, "
                         "updated_at = CURRENT_TIMESTAMP WHERE id = ?", (json.dumps(source_history), source_id))
            if before_commit:
                before_commit()
            conn.execute("RELEASE SAVEPOINT merge_duplicate")
            self._commit()
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT merge_duplicate")
            conn.execute("RELEASE SAVEPOINT merge_duplicate")
            raise
        return True

    # ------------------------------------------------------------ regressions (Studio #113)

    def _log_regression(self, report_id, regression, why, correction=False):
        return None

    def sweep_regressions(self):
        """Seed the Dec 7-8 four, then check every report filed since REGRESSIONS_SINCE that hasn't been checked.
        Returns how many reports were newly checked."""
        # A Database has one SQLite connection shared by request threads. Keep the
        # sweep's reads, inserts and commit together so two simultaneous
        # studio_get_report calls cannot commit across each other's live cursor.
        with self.db._write_lock:
            return self._sweep_regressions_locked()

    def _sweep_regressions_locked(self):
        conn = self._conn()
        seen = {r[0] for r in conn.execute("SELECT report_id FROM studio_regressions")}
        exists = {r[0] for r in conn.execute("SELECT id FROM app_feedback_reports")}
        added = 0
        for report_id, (flag, by_report, by_pr, fixed_pr, note) in REGRESSION_SEEDS.items():
            if report_id in exists and report_id not in seen:
                inserted = conn.execute(
                    "INSERT INTO studio_regressions (report_id, regression, caused_by_report, caused_by_pr, "
                    "fixed_by_pr, note, decided_by) VALUES (?, ?, ?, ?, ?, ?, 'claude') "
                    "ON CONFLICT(report_id) DO NOTHING",
                    (report_id, flag, by_report, by_pr, fixed_pr, note))
                seen.add(report_id)
                added += inserted.rowcount
        rows = conn.execute("SELECT id, title, raw_feedback FROM app_feedback_reports WHERE created_at >= ?",
                            (REGRESSIONS_SINCE,)).fetchall()
        fresh = [r for r in rows if r["id"] not in seen]
        if fresh:
            done = self._done_ids(include_watching=True)
        logged = []
        for row in fresh:
            flag, why = looks_like_regression(f"{row['title'] or ''}\n{row['raw_feedback'] or ''}", done)
            inserted = conn.execute(
                "INSERT INTO studio_regressions (report_id, regression, note, decided_by) "
                "VALUES (?, ?, ?, 'auto') ON CONFLICT(report_id) DO NOTHING",
                (row["id"], int(flag), why))
            if inserted.rowcount:
                logged.append((row["id"], flag, why))
        if added or logged:
            self._commit()
        for report_id, flag, why in logged:
            if flag:
                self.db.append_app_feedback_report_action(report_id, "regression",
                                                          f"Flagged as a regression (something that used to work). {why}")
            self._log_regression(report_id, flag, f"Checked automatically. {why}".strip())
        return added + len(logged)

    def regression(self, report_id):
        """The report's regression flag: {regression, caused_by_report, caused_by_pr, fixed_by_pr, note, decided_by}."""
        self.sweep_regressions()
        row = self._conn().execute("SELECT * FROM studio_regressions WHERE report_id = ?", (report_id,)).fetchone()
        if not row:
            return {"regression": False, "caused_by_report": None, "caused_by_pr": None, "fixed_by_pr": None,
                    "note": "", "decided_by": ""}
        return dict(dict(row), regression=bool(row["regression"]))

    def set_regression(self, report_id, regression, caused_by_report=None, caused_by_pr=None, fixed_by_pr=None,
                       note=None, by="curtis"):
        """Set or correct a report's regression flag and what caused it. None leaves a link as it is; 0 clears it."""
        if not self.report(report_id):
            raise Invalid(f"There's no report {report_id}.")
        current = self.regression(report_id)

        def number(value, name):
            if value is None or value == "":
                return current[name]
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise Invalid(f"{name} is a number, e.g. 101.")
            return value or None

        new = {"regression": bool(regression), "caused_by_report": number(caused_by_report, "caused_by_report"),
               "caused_by_pr": number(caused_by_pr, "caused_by_pr"), "fixed_by_pr": number(fixed_by_pr, "fixed_by_pr"),
               "note": current["note"] if note is None else _clean(note, 500)}
        if new["caused_by_report"] == report_id:
            raise Invalid("A report can't cause itself.")
        self._conn().execute(
            "INSERT INTO studio_regressions (report_id, regression, caused_by_report, caused_by_pr, fixed_by_pr, note, "
            "decided_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE "
            "SET regression = excluded.regression, caused_by_report = excluded.caused_by_report, caused_by_pr = "
            "excluded.caused_by_pr, fixed_by_pr = excluded.fixed_by_pr, note = excluded.note, decided_by = "
            "excluded.decided_by, updated_at = excluded.updated_at",
            (report_id, int(new["regression"]), new["caused_by_report"], new["caused_by_pr"], new["fixed_by_pr"],
             new["note"], by if by in WHO else ""))
        self._commit()
        if new["regression"]:
            cause = " ".join(bit for bit in (f"report #{new['caused_by_report']}" if new["caused_by_report"] else "",
                                             f"pull request #{new['caused_by_pr']}" if new["caused_by_pr"] else "") if bit)
            summary = "Marked a regression" + (f", caused by {cause.replace(' pull', ' and pull')}" if cause else "") + "."
        else:
            summary = "Marked not a regression."
        self.db.append_app_feedback_report_action(report_id, "regression", f"{summary} ({WHO.get(by, by)})")
        if new["regression"] != current["regression"]:
            self._log_regression(report_id, new["regression"], f"Set by {WHO.get(by, by)}.", correction=by == "curtis")
        return self.regression(report_id)

    def regression_summary(self, now=None):
        """For Now: regressions filed this week and last week (Monday to Sunday, Phoenix time), and the list,
        newest first, each with what caused it."""
        self.sweep_regressions()
        rows = self._conn().execute(
            "SELECT g.*, f.title, f.created_at, f.status FROM studio_regressions g JOIN app_feedback_reports f "
            "ON f.id = g.report_id WHERE g.regression = 1 ORDER BY f.created_at DESC, f.id DESC").fetchall()
        this_week = _week_start(((now or datetime.utcnow()) + PHOENIX).date())
        last_week = this_week - timedelta(days=7)
        counts, items = {"this_week": 0, "last_week": 0}, []
        for row in rows:
            try:
                filed = (datetime.fromisoformat(str(row["created_at"])[:19].replace("T", " ")) + PHOENIX).date()
            except ValueError:
                filed = None
            if filed and filed >= this_week:
                counts["this_week"] += 1
            elif filed and filed >= last_week:
                counts["last_week"] += 1
            items.append({"id": row["report_id"], "title": row["title"] or "", "created": str(row["created_at"])[:10],
                          "done": row["status"] == "done", "caused_by_report": row["caused_by_report"],
                          "caused_by_pr": row["caused_by_pr"], "fixed_by_pr": row["fixed_by_pr"], "note": row["note"] or ""})
        return dict(counts, reports=items[:20], total=len(items))

    # ------------------------------------------------------------ questions for him

    def set_execution_requirements(self, report_id, requirements=()):
        """Record capabilities an agent needs. This is scheduling data, never a Curtis task."""
        if not self.report(report_id):
            raise Invalid(f"There's no report {report_id}.")
        from core.chat.machine_lanes import validated_requirements

        requirements = validated_requirements(self._conn(), requirements, Invalid)
        self._conn().execute(
            "INSERT INTO studio_execution_requirements (report_id, requirements_json, updated_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE SET "
            "requirements_json = excluded.requirements_json, updated_at = excluded.updated_at",
            (report_id, json.dumps(requirements)))
        self._commit()
        return requirements

    def ask(self, report_id, question, options=(), recommended="", context="", asked_by="",
            action_label="", destination_url="", what_you_need_to_do=(), review_links=(),
            recommended_why="", needs_upload=False):
        """Save a decision or external task on its report, which waits until he answers or explicitly defers it."""
        report = self.report(report_id)
        if not report:
            raise Invalid(f"There's no report {report_id}.")
        question = _clean(question, 600)
        if not question:
            raise Invalid("What's the question?")
        options = [o for o in (_clean(o, 200) for o in (options or [])) if o][:6]
        recommended = _clean(recommended, 200)
        if recommended and options and recommended not in options:
            raise Invalid("recommended should be one of the options, word for word.")
        destination_url = _clean(destination_url, 500)
        if destination_url and not destination_url.startswith("/"):
            raise Invalid("destination_url should be a page inside Dieter, beginning with /.")
        steps = [s for s in (_clean(s, 240) for s in (what_you_need_to_do or [])) if s][:6]
        if steps:
            if not context or not action_label or len(options) < 2 or not recommended_why:
                raise Invalid("An external task needs why it is needed, an action label, at least two completion "
                              "choices, steps, and why the recommendation is best.")
            if len(steps) < 2:
                raise Invalid("An external task needs numbered steps that name where to do it and how to confirm it.")
        links = []
        for link in review_links or []:
            if not isinstance(link, dict):
                raise Invalid("review_links should contain label and url objects.")
            label, url = _clean(link.get("label"), 120), _clean(link.get("url"), 500)
            if not label or not (url.startswith("/") or url.startswith("https://") or url.startswith("http://")):
                raise Invalid("Each review link needs a label and a safe http, https, or internal / URL.")
            links.append({"label": label, "url": url})
        cur = self._conn().execute(
            "INSERT INTO studio_questions (report_id, question, options_json, recommended, context, asked_by, "
            "action_label, destination_url, steps_json, review_links_json, recommended_why, needs_upload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (report["id"], question, json.dumps(options, ensure_ascii=False), recommended, _clean(context, 1000),
             asked_by if asked_by in WHO else "", _clean(action_label, 120), destination_url,
             json.dumps(steps, ensure_ascii=False), json.dumps(links, ensure_ascii=False),
             _clean(recommended_why, 500), int(bool(needs_upload))))
        self._commit()
        self.db.append_app_feedback_report_action(report["id"], "asked", f"Question for Curtis: {question}")
        if report["status"] != "waiting":
            self.set_status(report["id"], "waiting", "Waiting on Curtis to answer a question.")
        return self.question(cur.lastrowid)

    def question(self, question_id):
        row = self._conn().execute("SELECT * FROM studio_questions WHERE id = ?", (question_id,)).fetchone()
        return self._question(row) if row else None

    def _question(self, row):
        q = dict(row)
        q["options"] = _loads(q.pop("options_json", "[]"), [])
        q["steps"] = _loads(q.pop("steps_json", "[]"), [])
        q["review_links"] = _loads(q.pop("review_links_json", "[]"), [])
        q["needs_upload"] = bool(q.get("needs_upload"))
        q["asked_by_label"] = WHO.get(q.get("asked_by") or "", "")
        q["open"] = not q.get("answered_at")
        return q

    def questions(self, report_id):
        """All of a report's questions, oldest first (answered ones keep their answer)."""
        return [self._question(r) for r in self._conn().execute(
            "SELECT * FROM studio_questions WHERE report_id = ? ORDER BY id", (report_id,))]

    def open_questions(self):
        """Every unanswered question on an active report, in the order to answer them: the report's priority, then
        oldest first. Each carries its report's id, title and priority."""
        rows = self._conn().execute(
            f"""SELECT q.*, f.title AS report_title FROM studio_questions q
                JOIN app_feedback_reports f ON f.id = q.report_id
                WHERE q.answered_at IS NULL AND COALESCE(f.status, 'open') IN ({','.join('?' * len(ACTIVE))})
                ORDER BY q.id""", ACTIVE).fetchall()
        order = self._order_map()
        rank = {p: i for i, p in enumerate(PRIORITIES)}
        out = []
        for row in rows:
            q = self._question(row)
            q["priority"] = (order.get(q["report_id"]) or {}).get("priority", "normal")
            out.append(q)
        out.sort(key=lambda q: rank.get(q["priority"], 1))
        return out

    def answer(self, question_id, answer, by="curtis"):
        """His answer: saved on the question and in the report's history. When it was the report's last open
        question, the report goes back to In progress for the next Claude or ChatGPT run."""
        q = self.question(question_id)
        if not q:
            raise Invalid(f"There's no question {question_id}.")
        if not q["open"]:
            raise Invalid("That question was already answered.")
        answer = str(answer or "").strip()[:2000]
        if not answer:
            raise Invalid("What's the answer?")
        approval = self._conn().execute(
            "SELECT * FROM studio_approval_requirements WHERE question_id = ?", (q["id"],)).fetchone()
        if approval and by != "curtis":
            raise Invalid("Only Curtis's recorded answer can satisfy this approval.")
        if not self._conn().execute(
                "UPDATE studio_questions SET answer = ?, answered_by = ?, answered_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND answered_at IS NULL", (answer, _clean(by, 40), q["id"])).rowcount:
            raise Invalid("That question was already answered.")
        if approval:
            approve_option = ("Yes, approve this expense" if approval["approval_class"] == "money"
                              else q["options"][0] if q["options"] else "")
            approved = bool(approve_option) and answer == approve_option
            self._conn().execute(
                "UPDATE studio_approval_requirements SET state = ?, answer = ?, approved_by = ?, "
                "answered_at = CURRENT_TIMESTAMP WHERE question_id = ?",
                ("approved" if approved else "denied", answer, by, q["id"]))
        self._commit()
        label = "Curtis" if by == "curtis" else (WHO.get(by, "") or _clean(by, 40) or "Assistant").title()
        self.db.append_app_feedback_report_action(q["report_id"], "answered",
                                                  f"Q: {q['question']}\n{label}: {answer}")
        left = self._conn().execute("SELECT count(*) FROM studio_questions WHERE report_id = ? AND answered_at IS NULL",
                                    (q["report_id"],)).fetchone()[0]
        report = self.report(q["report_id"])
        if not left and report and report["status"] == "waiting":
            self.set_status(report["id"], "in_progress", "GitHub confirmed the merge." if by == "github"
                            else "Curtis answered; back to Claude.")
        return dict(self.question(q["id"]), left_on_report=left)

    # ------------------------------------------------------------ Codex archive

    def archive_codex_runs(self):
        """Copy each report's old Codex runs onto the report, once. Returns how many reports were filled in."""
        conn = self._conn()
        has_runs = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_feedback_codex_runs'").fetchone()
        if not has_runs:
            return 0
        cols = {r[1] for r in conn.execute("PRAGMA table_info(app_feedback_codex_runs)")}
        want = [c for c in ("id", "status", "plan", "result_note", "worker_name", "created_at", "started_at", "finished_at")
                if c in cols]
        pending = conn.execute(
            """SELECT DISTINCT r.report_id FROM app_feedback_codex_runs r
               JOIN app_feedback_reports f ON f.id = r.report_id
               WHERE COALESCE(f.codex_history_json, '') = ''""").fetchall()
        for (report_id,) in pending:
            runs = conn.execute(f"SELECT {','.join(want)} FROM app_feedback_codex_runs WHERE report_id = ? ORDER BY id",
                                (report_id,)).fetchall()
            conn.execute("UPDATE app_feedback_reports SET codex_history_json = ? WHERE id = ?",
                         (json.dumps([dict(r) for r in runs], ensure_ascii=False), report_id))
        if pending:
            self._commit()
        return len(pending)
