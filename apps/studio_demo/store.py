"""Small workspace-scoped SQLite store for the standalone synthetic demo."""

import sqlite3
from pathlib import Path
from typing import Any


SCHEMA = """
CREATE TABLE IF NOT EXISTS demo_workspaces (
  id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_reports (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, title TEXT NOT NULL,
  status TEXT NOT NULL, lane TEXT NOT NULL, blocked_reason TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL, cost_cents INTEGER NOT NULL DEFAULT 0,
  autonomy TEXT NOT NULL DEFAULT 'Review every change'
);
CREATE TABLE IF NOT EXISTS demo_history (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
  happened_at TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_questions (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
  prompt TEXT NOT NULL, answer TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS demo_approvals (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
  label TEXT NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_jobs (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
  state TEXT NOT NULL, runner TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_claims (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, job_id INTEGER NOT NULL,
  state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_audit (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, happened_at TEXT NOT NULL
);
"""


class DemoStore:
    """All resource reads require the workspace fixed when the store is created."""

    def __init__(self, path: str | Path, workspace_id: int):
        self.path = str(path)
        self.workspace_id = workspace_id

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return conn

    def workspace(self) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM demo_workspaces WHERE id = ?", (self.workspace_id,)).fetchone()
        return dict(row) if row else None

    def reports(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM demo_reports WHERE workspace_id = ? ORDER BY id", (self.workspace_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def report(self, report_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM demo_reports WHERE id = ? AND workspace_id = ?",
                (report_id, self.workspace_id),
            ).fetchone()
            if not row:
                return None
            report = dict(row)
            for name in ("history", "questions", "approvals"):
                report[name] = [dict(item) for item in conn.execute(
                    f"SELECT * FROM demo_{name} WHERE report_id = ? AND workspace_id = ? ORDER BY id",
                    (report_id, self.workspace_id),
                ).fetchall()]
            report["jobs"] = [dict(item) for item in conn.execute(
                "SELECT * FROM demo_jobs WHERE report_id = ? AND workspace_id = ? ORDER BY id",
                (report_id, self.workspace_id),
            ).fetchall()]
        return report

    def questions(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT q.*, r.title FROM demo_questions q
                   JOIN demo_reports r ON r.id = q.report_id AND r.workspace_id = q.workspace_id
                   WHERE q.workspace_id = ? ORDER BY q.id""", (self.workspace_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def claims(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM demo_claims WHERE workspace_id = ?", (self.workspace_id,)).fetchall()
        return [dict(row) for row in rows]

    def audit(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM demo_audit WHERE workspace_id = ? ORDER BY id", (self.workspace_id,)).fetchall()
        return [dict(row) for row in rows]

    def metrics(self) -> dict[str, Any]:
        reports = self.reports()
        return {
            "queued": sum(item["lane"] == "Queued" for item in reports),
            "active": sum(item["lane"] == "Building" for item in reports),
            "blocked": sum(bool(item["blocked_reason"]) for item in reports),
            "cost_cents": sum(item["cost_cents"] for item in reports),
        }


def initialize(path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)


def seed(path: str | Path) -> None:
    """Create two synthetic workspaces. Re-running restores the same safe fixture."""
    initialize(path)
    with sqlite3.connect(path) as conn:
        for table in ("claims", "jobs", "approvals", "questions", "history", "reports", "audit", "workspaces"):
            conn.execute(f"DELETE FROM demo_{table}")
        conn.executemany("INSERT INTO demo_workspaces VALUES (?, ?, ?)", [
            (1, "sample", "Sample workspace"), (2, "other", "Other synthetic workspace")
        ])
        conn.executemany("INSERT INTO demo_reports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (101, 1, "Add a keyboard shortcut", "in_progress", "Building", "", "A harmless synthetic change is being prepared.", 0, "Review every change"),
            (102, 1, "Clarify setup instructions", "open", "Queued", "Waiting for the active lane", "A documentation-only example queued behind the active job.", 0, "Draft only"),
            (103, 1, "Choose the empty-state wording", "waiting", "Needs review", "Owner decision required", "A visible wording choice is paused for review.", 0, "Ask before changes"),
            (201, 2, "Private fixture from workspace two", "open", "Queued", "", "Must never appear in workspace one.", 0, "Draft only"),
        ])
        conn.executemany("INSERT INTO demo_history VALUES (?, ?, ?, ?, ?)", [
            (1, 1, 101, "Today 09:00", "Queued with synthetic inputs"),
            (2, 1, 101, "Today 09:02", "Local demo runner recorded a claim"),
            (3, 1, 103, "Yesterday", "Paused before changing visible wording"),
            (4, 2, 201, "Private", "Workspace two history"),
        ])
        conn.executemany("INSERT INTO demo_questions VALUES (?, ?, ?, ?, ?)", [
            (1, 1, 103, "Which empty-state wording should the demo use?", ""),
            (2, 2, 201, "Workspace two private question", ""),
        ])
        conn.executemany("INSERT INTO demo_approvals VALUES (?, ?, ?, ?, ?)", [
            (1, 1, 101, "Create draft change", "approved"),
            (2, 1, 101, "Merge", "disabled in demo"),
            (3, 1, 101, "Deploy", "disabled in demo"),
            (4, 2, 201, "Private approval", "pending"),
        ])
        conn.executemany("INSERT INTO demo_jobs VALUES (?, ?, ?, ?, ?)", [
            (1, 1, 101, "claimed", "synthetic-local-runner"),
            (2, 2, 201, "queued", "private-runner"),
        ])
        conn.executemany("INSERT INTO demo_claims VALUES (?, ?, ?, ?)", [
            (1, 1, 1, "active"), (2, 2, 2, "private")
        ])
        conn.executemany("INSERT INTO demo_audit VALUES (?, ?, ?, ?, ?)", [
            (1, 1, "workspace.seeded", "Synthetic records only", "Today 08:59"),
            (2, 1, "job.claimed", "Job 1 by synthetic-local-runner", "Today 09:02"),
            (3, 2, "private.event", "Workspace two only", "Private"),
        ])
