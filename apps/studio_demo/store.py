"""Small workspace-scoped SQLite store for the standalone synthetic demo."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .policy import WorkspaceAccessDenied, WorkspaceContext, WorkspacePolicyBlocked


SCHEMA = """
CREATE TABLE IF NOT EXISTS demo_workspaces (
  id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  emergency_stop INTEGER NOT NULL DEFAULT 0, max_concurrency INTEGER NOT NULL DEFAULT 1,
  max_daily_jobs INTEGER NOT NULL DEFAULT 1, max_cost_cents INTEGER NOT NULL DEFAULT 0,
  allow_merge INTEGER NOT NULL DEFAULT 0, allow_deploy INTEGER NOT NULL DEFAULT 0,
  allow_egress INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS demo_memberships (
  workspace_id INTEGER NOT NULL, actor_id TEXT NOT NULL, role TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (workspace_id, actor_id)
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
  state TEXT NOT NULL, expires_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS demo_audit (
  id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, happened_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_runners (
  id TEXT NOT NULL, workspace_id INTEGER NOT NULL, actor_id TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (workspace_id, id)
);
CREATE TABLE IF NOT EXISTS demo_exports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
  actor_id TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_repositories (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
  name TEXT NOT NULL, canonical_path TEXT NOT NULL, protected_paths TEXT NOT NULL DEFAULT '[]',
  active INTEGER NOT NULL DEFAULT 1, UNIQUE (workspace_id, canonical_path)
);
CREATE TABLE IF NOT EXISTS demo_runner_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
  repository_id INTEGER NOT NULL, instruction TEXT NOT NULL, relative_path TEXT NOT NULL,
  expected_text TEXT NOT NULL, replacement_text TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL DEFAULT 'queued', runner_id TEXT NOT NULL DEFAULT '',
  result_diff TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_provider_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL,
  provider TEXT NOT NULL, input_units INTEGER NOT NULL, output_units INTEGER NOT NULL,
  cost_cents INTEGER NOT NULL, happened_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS demo_audit_no_update BEFORE UPDATE ON demo_audit
BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS demo_audit_no_delete BEFORE DELETE ON demo_audit
BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
"""


class DemoStore:
    """All resource reads require the workspace fixed when the store is created."""

    def __init__(self, path: str | Path, context: WorkspaceContext):
        self.path = str(path)
        self.context = context
        self.workspace_id = context.workspace_id

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return conn

    def _authorize(self, conn: sqlite3.Connection, roles: tuple[str, ...] = ("owner", "reviewer", "runner")) -> str:
        row = conn.execute(
            "SELECT role FROM demo_memberships WHERE workspace_id = ? AND actor_id = ? AND active = 1",
            (self.workspace_id, self.context.actor_id),
        ).fetchone()
        if not row or row["role"] not in roles:
            raise WorkspaceAccessDenied("Active workspace role required")
        return str(row["role"])

    def _audit(self, conn: sqlite3.Connection, action: str, detail: str) -> None:
        conn.execute(
            "INSERT INTO demo_audit (workspace_id, action, detail, happened_at) VALUES (?, ?, ?, ?)",
            (self.workspace_id, action, detail, datetime.now(UTC).isoformat()),
        )

    def workspace(self) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM demo_workspaces WHERE id = ?", (self.workspace_id,)).fetchone()
            if row:
                self._authorize(conn)
        return dict(row) if row else None

    def reports(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            self._authorize(conn)
            rows = conn.execute(
                "SELECT * FROM demo_reports WHERE workspace_id = ? ORDER BY id", (self.workspace_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def report(self, report_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            self._authorize(conn)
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
            self._authorize(conn)
            rows = conn.execute(
                """SELECT q.*, r.title FROM demo_questions q
                   JOIN demo_reports r ON r.id = q.report_id AND r.workspace_id = q.workspace_id
                   WHERE q.workspace_id = ? ORDER BY q.id""", (self.workspace_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def claims(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            self._authorize(conn)
            rows = conn.execute("SELECT * FROM demo_claims WHERE workspace_id = ?", (self.workspace_id,)).fetchall()
        return [dict(row) for row in rows]

    def audit(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            self._authorize(conn, ("owner", "reviewer"))
            rows = conn.execute("SELECT * FROM demo_audit WHERE workspace_id = ? ORDER BY id", (self.workspace_id,)).fetchall()
        return [dict(row) for row in rows]

    def set_emergency_stop(self, enabled: bool) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            conn.execute("UPDATE demo_workspaces SET emergency_stop = ? WHERE id = ?", (int(enabled), self.workspace_id))
            self._audit(conn, "policy.emergency_stop", "enabled" if enabled else "disabled")

    def emergency_stopped(self) -> bool:
        with self._conn() as conn:
            self._authorize(conn)
            row = conn.execute("SELECT emergency_stop FROM demo_workspaces WHERE id = ?",
                               (self.workspace_id,)).fetchone()
        return not row or bool(row[0])

    def admit_job(self, report_id: int, cost_cents: int = 0, requests_egress: bool = False) -> int:
        with self._conn() as conn:
            self._authorize(conn, ("owner", "reviewer"))
            workspace = conn.execute("SELECT * FROM demo_workspaces WHERE id = ?", (self.workspace_id,)).fetchone()
            report = conn.execute("SELECT id FROM demo_reports WHERE id = ? AND workspace_id = ?", (report_id, self.workspace_id)).fetchone()
            if not workspace or not report:
                raise WorkspaceAccessDenied("Workspace-owned report required")
            if workspace["emergency_stop"]:
                raise WorkspacePolicyBlocked("Emergency stop is enabled")
            active = conn.execute("SELECT COUNT(*) FROM demo_jobs WHERE workspace_id = ? AND state IN ('queued', 'claimed')", (self.workspace_id,)).fetchone()[0]
            daily = conn.execute("SELECT COUNT(*) FROM demo_jobs WHERE workspace_id = ?", (self.workspace_id,)).fetchone()[0]
            if active >= workspace["max_concurrency"] or daily >= workspace["max_daily_jobs"]:
                raise WorkspacePolicyBlocked("Workspace job limit reached")
            if cost_cents > workspace["max_cost_cents"]:
                raise WorkspacePolicyBlocked("Workspace cost limit reached")
            if requests_egress and not workspace["allow_egress"]:
                raise WorkspacePolicyBlocked("Network egress is disabled")
            job_id = conn.execute("INSERT INTO demo_jobs (workspace_id, report_id, state, runner) VALUES (?, ?, 'queued', '')", (self.workspace_id, report_id)).lastrowid
            self._audit(conn, "job.admitted", f"job:{job_id}")
            return int(job_id)

    def claim_job(self, job_id: int, runner_id: str) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("runner",))
            workspace = conn.execute("SELECT emergency_stop FROM demo_workspaces WHERE id = ?", (self.workspace_id,)).fetchone()
            if workspace["emergency_stop"]:
                raise WorkspacePolicyBlocked("Emergency stop is enabled")
            runner = conn.execute("SELECT * FROM demo_runners WHERE id = ? AND workspace_id = ? AND actor_id = ?", (runner_id, self.workspace_id, self.context.actor_id)).fetchone()
            job = conn.execute("SELECT * FROM demo_jobs WHERE id = ? AND workspace_id = ? AND state = 'queued'", (job_id, self.workspace_id)).fetchone()
            if not runner or runner["revoked"] or not job:
                raise WorkspaceAccessDenied("Active workspace runner and queued job required")
            conn.execute("UPDATE demo_jobs SET state = 'claimed', runner = ? WHERE id = ?", (runner_id, job_id))
            expires = datetime.now(UTC).replace(microsecond=0).isoformat()
            conn.execute("INSERT INTO demo_claims (workspace_id, job_id, state, expires_at) VALUES (?, ?, 'active', ?)", (self.workspace_id, job_id, expires))
            self._audit(conn, "job.claimed", f"job:{job_id};runner:{runner_id}")

    def revoke_runner(self, runner_id: str) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            changed = conn.execute(
                "UPDATE demo_runners SET revoked = 1 WHERE id = ? AND workspace_id = ?",
                (runner_id, self.workspace_id),
            ).rowcount
            if not changed:
                raise WorkspaceAccessDenied("Workspace-owned runner required")
            conn.execute(
                "UPDATE demo_claims SET state = 'revoked' WHERE workspace_id = ? AND job_id IN "
                "(SELECT id FROM demo_jobs WHERE workspace_id = ? AND runner = ?)",
                (self.workspace_id, self.workspace_id, runner_id),
            )
            self._audit(conn, "runner.revoked", f"runner:{runner_id}")

    def renew_claim(self, job_id: int, runner_id: str, expires_at: str) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("runner",))
            workspace = conn.execute("SELECT emergency_stop FROM demo_workspaces WHERE id = ?", (self.workspace_id,)).fetchone()
            runner = conn.execute(
                "SELECT revoked FROM demo_runners WHERE id = ? AND workspace_id = ? AND actor_id = ?",
                (runner_id, self.workspace_id, self.context.actor_id),
            ).fetchone()
            claim = conn.execute(
                "SELECT id FROM demo_claims WHERE workspace_id = ? AND job_id = ? AND state = 'active'",
                (self.workspace_id, job_id),
            ).fetchone()
            if workspace["emergency_stop"]:
                raise WorkspacePolicyBlocked("Emergency stop is enabled")
            if not runner or runner["revoked"] or not claim:
                raise WorkspaceAccessDenied("Active workspace claim required")
            conn.execute("UPDATE demo_claims SET expires_at = ? WHERE id = ?", (expires_at, claim["id"]))
            self._audit(conn, "claim.renewed", f"job:{job_id};runner:{runner_id}")

    def export_workspace(self) -> dict[str, Any]:
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            result = {}
            for name in ("workspaces", "memberships", "reports", "history", "questions", "approvals", "jobs", "claims", "repositories", "runner_jobs", "provider_usage", "audit"):
                column = "id" if name == "workspaces" else "workspace_id"
                result[name] = [dict(row) for row in conn.execute(f"SELECT * FROM demo_{name} WHERE {column} = ?", (self.workspace_id,)).fetchall()]
            conn.execute("INSERT INTO demo_exports (workspace_id, actor_id, created_at) VALUES (?, ?, ?)", (self.workspace_id, self.context.actor_id, datetime.now(UTC).isoformat()))
            self._audit(conn, "workspace.exported", "scoped export created")
            return json.loads(json.dumps(result))

    def remove_workspace_data(self) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            for name in ("provider_usage", "runner_jobs", "repositories", "claims", "jobs", "approvals", "questions", "history", "reports", "runners", "exports"):
                conn.execute(f"DELETE FROM demo_{name} WHERE workspace_id = ?", (self.workspace_id,))
            self._audit(conn, "workspace.data_removed", "workspace-owned operational records removed")

    def add_repository(self, name: str, canonical_path: str, protected_paths: list[str]) -> int:
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            repository_id = conn.execute(
                "INSERT INTO demo_repositories (workspace_id, name, canonical_path, protected_paths) VALUES (?, ?, ?, ?)",
                (self.workspace_id, name, canonical_path, json.dumps(protected_paths)),
            ).lastrowid
            self._audit(conn, "repository.added", f"repository:{repository_id}")
            return int(repository_id)

    def repository(self, repository_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            self._authorize(conn)
            row = conn.execute(
                "SELECT * FROM demo_repositories WHERE id = ? AND workspace_id = ? AND active = 1",
                (repository_id, self.workspace_id),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["protected_paths"] = json.loads(result["protected_paths"])
        return result

    def queue_runner_job(self, repository_id: int, instruction: str, relative_path: str,
                         expected_text: str, replacement_text: str, nonce: str) -> int:
        with self._conn() as conn:
            self._authorize(conn, ("owner", "reviewer"))
            repository = conn.execute(
                "SELECT id FROM demo_repositories WHERE id = ? AND workspace_id = ? AND active = 1",
                (repository_id, self.workspace_id),
            ).fetchone()
            if not repository:
                raise WorkspaceAccessDenied("Workspace-owned repository required")
            job_id = conn.execute(
                """INSERT INTO demo_runner_jobs
                   (workspace_id, repository_id, instruction, relative_path, expected_text,
                    replacement_text, nonce, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (self.workspace_id, repository_id, instruction, relative_path, expected_text,
                 replacement_text, nonce, datetime.now(UTC).isoformat()),
            ).lastrowid
            self._audit(conn, "runner_job.queued", f"job:{job_id};repository:{repository_id}")
            return int(job_id)

    def claim_runner_job(self, job_id: int, runner_id: str) -> dict[str, Any]:
        with self._conn() as conn:
            self._authorize(conn, ("runner",))
            runner = conn.execute(
                "SELECT revoked FROM demo_runners WHERE id = ? AND workspace_id = ? AND actor_id = ?",
                (runner_id, self.workspace_id, self.context.actor_id),
            ).fetchone()
            job = conn.execute(
                "SELECT * FROM demo_runner_jobs WHERE id = ? AND workspace_id = ? AND state = 'queued'",
                (job_id, self.workspace_id),
            ).fetchone()
            if not runner or runner["revoked"] or not job:
                raise WorkspaceAccessDenied("Active workspace runner and queued job required")
            changed = conn.execute(
                "UPDATE demo_runner_jobs SET state = 'claimed', runner_id = ? WHERE id = ? AND state = 'queued'",
                (runner_id, job_id),
            ).rowcount
            if changed != 1:
                raise WorkspaceAccessDenied("Runner job is no longer claimable")
            self._audit(conn, "runner_job.claimed", f"job:{job_id};runner:{runner_id}")
            return dict(job)

    def finish_runner_job(self, job_id: int, runner_id: str, result_diff: str) -> None:
        with self._conn() as conn:
            self._authorize(conn, ("runner",))
            runner = conn.execute(
                "SELECT revoked FROM demo_runners WHERE id = ? AND workspace_id = ? AND actor_id = ?",
                (runner_id, self.workspace_id, self.context.actor_id),
            ).fetchone()
            if not runner or runner["revoked"]:
                raise WorkspaceAccessDenied("Active runner claim required")
            changed = conn.execute(
                """UPDATE demo_runner_jobs SET state = 'review', result_diff = ?
                   WHERE id = ? AND workspace_id = ? AND runner_id = ? AND state = 'claimed'""",
                (result_diff, job_id, self.workspace_id, runner_id),
            ).rowcount
            if changed != 1:
                raise WorkspaceAccessDenied("Active runner claim required")
            self._audit(conn, "runner_job.finished", f"job:{job_id};review_required")

    def runner_job(self, job_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            self._authorize(conn)
            row = conn.execute(
                "SELECT * FROM demo_runner_jobs WHERE id = ? AND workspace_id = ?",
                (job_id, self.workspace_id),
            ).fetchone()
        return dict(row) if row else None

    def record_provider_usage(self, provider: str, input_units: int, output_units: int,
                              cost_cents: int) -> int:
        """Atomically admit metered fake-provider work beneath every caller."""
        if provider != "deterministic-fake":
            raise WorkspacePolicyBlocked("Real providers are disabled")
        if min(input_units, output_units, cost_cents) < 0:
            raise WorkspacePolicyBlocked("Provider usage must be non-negative")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._authorize(conn, ("owner", "reviewer"))
            workspace = conn.execute(
                "SELECT emergency_stop, max_cost_cents FROM demo_workspaces WHERE id = ?",
                (self.workspace_id,),
            ).fetchone()
            if not workspace or workspace["emergency_stop"]:
                raise WorkspacePolicyBlocked("Emergency stop is enabled")
            used = conn.execute(
                "SELECT COALESCE(SUM(cost_cents), 0) FROM demo_provider_usage WHERE workspace_id = ?",
                (self.workspace_id,),
            ).fetchone()[0]
            if used + cost_cents > workspace["max_cost_cents"]:
                raise WorkspacePolicyBlocked("Workspace provider budget reached")
            usage_id = conn.execute(
                """INSERT INTO demo_provider_usage
                   (workspace_id, provider, input_units, output_units, cost_cents, happened_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (self.workspace_id, provider, input_units, output_units, cost_cents,
                 datetime.now(UTC).isoformat()),
            ).lastrowid
            self._audit(conn, "provider.usage_recorded", f"provider:{provider};cost_cents:{cost_cents}")
            return int(usage_id)

    def provider_usage(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            self._authorize(conn, ("owner", "reviewer"))
            rows = conn.execute(
                "SELECT * FROM demo_provider_usage WHERE workspace_id = ? ORDER BY id",
                (self.workspace_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def require_approval(self, action: str) -> None:
        """Fail closed for every side effect not enabled by workspace policy."""
        columns = {"merge": "allow_merge", "deploy": "allow_deploy"}
        if action not in columns:
            raise WorkspacePolicyBlocked("Unsupported external action")
        with self._conn() as conn:
            self._authorize(conn, ("owner",))
            allowed = conn.execute(
                f"SELECT {columns[action]} FROM demo_workspaces WHERE id = ?",
                (self.workspace_id,),
            ).fetchone()
            if not allowed or not allowed[0]:
                raise WorkspacePolicyBlocked(f"{action.title()} approval is disabled")

    def metrics(self) -> dict[str, Any]:
        reports = self.reports()
        workspace = self.workspace() or {}
        usage = self.provider_usage()
        return {
            "queued": sum(item["lane"] == "Queued" for item in reports),
            "active": sum(item["lane"] == "Building" for item in reports),
            "blocked": sum(bool(item["blocked_reason"]) for item in reports),
            "cost_cents": sum(item["cost_cents"] for item in reports),
            "provider_cost_cents": sum(item["cost_cents"] for item in usage),
            "provider_budget_cents": workspace.get("max_cost_cents", 0),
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
        # Seeding is the one explicit local-demo reset boundary; runtime callers
        # cannot mutate or delete audit evidence.
        conn.execute("DROP TRIGGER IF EXISTS demo_audit_no_update")
        conn.execute("DROP TRIGGER IF EXISTS demo_audit_no_delete")
        for table in ("provider_usage", "runner_jobs", "repositories", "claims", "jobs", "approvals", "questions", "history", "reports", "audit", "runners", "exports", "memberships", "workspaces"):
            conn.execute(f"DELETE FROM demo_{table}")
        conn.executemany("INSERT INTO demo_workspaces (id, slug, name) VALUES (?, ?, ?)", [
            (1, "sample", "Sample workspace"), (2, "other", "Other synthetic workspace")
        ])
        conn.executemany("INSERT INTO demo_memberships VALUES (?, ?, ?, 1)", [
            (1, "sample-owner", "owner"), (1, "sample-reviewer", "reviewer"),
            (1, "sample-runner", "runner"), (2, "other-owner", "owner")
        ])
        conn.execute("INSERT INTO demo_runners VALUES ('synthetic-local-runner', 1, 'sample-runner', 0)")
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
        conn.executemany("INSERT INTO demo_claims (id, workspace_id, job_id, state) VALUES (?, ?, ?, ?)", [
            (1, 1, 1, "active"), (2, 2, 2, "private")
        ])
        conn.executemany("INSERT INTO demo_audit VALUES (?, ?, ?, ?, ?)", [
            (1, 1, "workspace.seeded", "Synthetic records only", "Today 08:59"),
            (2, 1, "job.claimed", "Job 1 by synthetic-local-runner", "Today 09:02"),
            (3, 2, "private.event", "Workspace two only", "Private"),
        ])
        conn.executescript("""
        CREATE TRIGGER demo_audit_no_update BEFORE UPDATE ON demo_audit
        BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
        CREATE TRIGGER demo_audit_no_delete BEFORE DELETE ON demo_audit
        BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
        """)
