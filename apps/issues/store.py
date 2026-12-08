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
from datetime import datetime

STATUSES = ("open", "in_progress", "needs_session", "waiting", "ready_for_review", "done")
STATUS_LABELS = {
    "open": "New",
    "triaged": "New",
    "sent": "With Claude",  # sent as a GitHub issue, before Studio stopped doing that
    "in_progress": "In progress",
    "needs_session": "Needs a session on your laptop",
    "waiting": "Waiting on you",
    "ready_for_review": "Ready to check",
    "done": "Done",
}
ACTIVE = ("open", "triaged", "sent", "in_progress", "needs_session", "waiting", "ready_for_review")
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
    answered_at TEXT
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
CREATE TABLE IF NOT EXISTS studio_report_order (
    report_id INTEGER PRIMARY KEY,
    priority TEXT DEFAULT 'normal',
    after_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studio_pictures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    position INTEGER DEFAULT 0,
    filename TEXT DEFAULT '',
    content_type TEXT DEFAULT '',
    data BLOB NOT NULL,
    added_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

MAX_PICTURES = 10  # per send
MAX_PICTURE_BYTES = 25 * 1024 * 1024  # the same per-file limit as Media


class Invalid(ValueError):
    pass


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


class StudioStore:
    def __init__(self, db):
        self.db, self._ready = db, False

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

    def _order_map(self):
        return {r["report_id"]: {"priority": r["priority"] if r["priority"] in PRIORITIES else "normal",
                                 "after": [int(n) for n in _loads(r["after_json"], []) if str(n).isdigit()]}
                for r in self._conn().execute("SELECT * FROM studio_report_order")}

    def _open_question_counts(self):
        return {r["report_id"]: r["n"] for r in self._conn().execute(
            "SELECT report_id, count(*) AS n FROM studio_questions WHERE answered_at IS NULL GROUP BY 1")}

    def _done_ids(self):
        return {r[0] for r in self._conn().execute("SELECT id FROM app_feedback_reports WHERE status = 'done' "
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

    def _shape(self, row, order=None, questions=None, done=()):
        report = dict(row)
        status = report.get("status") or "open"
        report["status"] = status
        report["status_label"] = STATUS_LABELS.get(status, status.replace("_", " ").title())
        report["history"] = _loads(report.get("audit_action_history_json"), [])
        report["codex_history"] = _loads(report.get("codex_history_json"), [])
        report["old_plan"] = report.get("audit_plan") or ""
        report["created"] = str(report.get("created_at") or "")[:10]
        report["age_days"] = _days_since(report.get("created_at"))
        report["stale"] = status in ACTIVE and status not in ("ready_for_review", "waiting") and \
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
        return report

    # ------------------------------------------------------------ changes

    def set_status(self, report_id, status, note=""):
        if status not in STATUSES:
            raise ValueError(status)
        self._conn().execute("UPDATE app_feedback_reports SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (status, report_id))
        self._commit()
        self.db.append_app_feedback_report_action(report_id, "status", note or f"Marked {STATUS_LABELS[status]}.")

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
        """Soft delete: the report and everything on it stay in the database and can be restored. Studio shows it
        under Deleted; who deleted it and when is kept (a build or script never deletes for good)."""
        self._conn().execute("INSERT OR REPLACE INTO studio_deleted_reports (report_id, deleted_by) VALUES (?, ?)",
                             (int(report_id), str(by or "")[:120]))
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

    # ------------------------------------------------------------ questions for him

    def set_execution_requirements(self, report_id, requirements=()):
        """Record capabilities an agent needs. This is scheduling data, never a Curtis task."""
        if not self.report(report_id):
            raise Invalid(f"There's no report {report_id}.")
        allowed = {"pc_repo", "dieter_connector"}
        requirements = sorted(set(requirements or ()))
        if any(r not in allowed for r in requirements):
            raise Invalid("requirements can contain pc_repo and dieter_connector.")
        self._conn().execute(
            "INSERT INTO studio_execution_requirements (report_id, requirements_json, updated_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP) ON CONFLICT(report_id) DO UPDATE SET "
            "requirements_json = excluded.requirements_json, updated_at = excluded.updated_at",
            (report_id, json.dumps(requirements)))
        self._commit()
        return requirements

    def ask(self, report_id, question, options=(), recommended="", context="", asked_by="",
            action_label="", destination_url=""):
        """An assistant needs him to decide something: the question is saved on the report, which waits on him."""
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
        cur = self._conn().execute(
            "INSERT INTO studio_questions (report_id, question, options_json, recommended, context, asked_by, "
            "action_label, destination_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (report["id"], question, json.dumps(options, ensure_ascii=False), recommended, _clean(context, 1000),
             asked_by if asked_by in WHO else "", _clean(action_label, 120), destination_url))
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
        self._conn().execute("UPDATE studio_questions SET answer = ?, answered_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (answer, q["id"]))
        self._commit()
        self.db.append_app_feedback_report_action(q["report_id"], "answered",
                                                  f"Q: {q['question']}\nCurtis: {answer}")
        left = self._conn().execute("SELECT count(*) FROM studio_questions WHERE report_id = ? AND answered_at IS NULL",
                                    (q["report_id"],)).fetchone()[0]
        report = self.report(q["report_id"])
        if not left and report and report["status"] == "waiting":
            self.set_status(report["id"], "in_progress", "Curtis answered; back to Claude.")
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
