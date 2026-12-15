"""Privacy-bounded experiment telemetry for staged builds (Studio #173)."""

from __future__ import annotations

import re
import time


IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")
ASSIGNMENTS = {"control", "staged"}
ROLES = {"single", "plan", "build", "review", "repair"}
OUTCOMES = {"complete", "pass", "fail", "repair", "cancelled", "unknown"}
SEVERITIES = {"low", "medium", "high"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS staged_build_experiments (
    user_id INTEGER NOT NULL,
    build_id INTEGER NOT NULL,
    task_id TEXT NOT NULL,
    task_stratum TEXT NOT NULL,
    assignment TEXT NOT NULL,
    runner TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    cli_version TEXT,
    started_at REAL NOT NULL,
    ended_at REAL,
    first_pass_success INTEGER,
    repair_attempts INTEGER NOT NULL DEFAULT 0,
    extra_test_runs INTEGER NOT NULL DEFAULT 0,
    files_changed_after_review INTEGER NOT NULL DEFAULT 0,
    lines_changed_after_review INTEGER NOT NULL DEFAULT 0,
    ci_outcome TEXT NOT NULL DEFAULT 'unknown',
    merge_outcome TEXT NOT NULL DEFAULT 'unknown',
    deploy_outcome TEXT NOT NULL DEFAULT 'unknown',
    regression_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, build_id)
);
CREATE TABLE IF NOT EXISTS staged_build_stage_events (
    user_id INTEGER NOT NULL,
    build_id INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    role TEXT NOT NULL,
    tier TEXT NOT NULL,
    actual_model TEXT,
    started_at REAL NOT NULL,
    ended_at REAL NOT NULL,
    outcome TEXT NOT NULL,
    finding_low INTEGER NOT NULL DEFAULT 0,
    finding_medium INTEGER NOT NULL DEFAULT 0,
    finding_high INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, build_id, sequence)
);
CREATE INDEX IF NOT EXISTS staged_build_experiment_lookup
    ON staged_build_experiments (user_id, assignment, runner, task_stratum);
"""


class InvalidTelemetry(ValueError):
    pass


def _identifier(value, field, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise InvalidTelemetry(f"{field} must be a short identifier")
    return value


def _count(value, field):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise InvalidTelemetry(f"{field} must be a non-negative integer")
    return value


def _timestamp(value, field):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        raise InvalidTelemetry(f"{field} must be a non-negative timestamp")
    return float(value)


class StagedTelemetryStore:
    """Store comparable numeric outcomes; no free-form content is accepted."""

    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def assign(self, user_id, build_id, *, task_id, task_stratum, assignment, runner,
               profile_name, profile_version, cli_version=None, started_at=None):
        for value, field in ((task_id, "task_id"), (task_stratum, "task_stratum"),
                             (runner, "runner"), (profile_name, "profile_name")):
            _identifier(value, field)
        _identifier(cli_version, "cli_version", optional=True)
        if assignment not in ASSIGNMENTS:
            raise InvalidTelemetry("assignment must be control or staged")
        if not isinstance(profile_version, int) or isinstance(profile_version, bool) or profile_version < 1:
            raise InvalidTelemetry("profile_version must be positive")
        started_at = _timestamp(time.time() if started_at is None else started_at, "started_at")
        conn = self._conn()
        existing = conn.execute(
            "SELECT * FROM staged_build_experiments WHERE user_id=? AND build_id=?",
            [user_id, build_id],
        ).fetchone()
        assignment_values = {
            "task_id": task_id, "task_stratum": task_stratum, "assignment": assignment,
            "runner": runner, "profile_name": profile_name, "profile_version": profile_version,
            "cli_version": cli_version, "started_at": started_at,
        }
        if existing:
            if any(existing[name] != value for name, value in assignment_values.items()):
                raise InvalidTelemetry("experiment assignment is immutable")
            return
        conn.execute(
            """INSERT INTO staged_build_experiments
               (user_id,build_id,task_id,task_stratum,assignment,runner,profile_name,
                profile_version,cli_version,started_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [user_id, build_id, task_id, task_stratum, assignment, runner, profile_name,
             profile_version, cli_version, started_at],
        )
        self.db._commit()

    def stage(self, user_id, build_id, sequence, *, role, tier, actual_model,
              started_at, ended_at, outcome, findings=None):
        _count(sequence, "sequence")
        if role not in ROLES or tier not in {"economical", "strong"}:
            raise InvalidTelemetry("invalid role or tier")
        _identifier(actual_model, "actual_model", optional=True)
        started_at, ended_at = _timestamp(started_at, "started_at"), _timestamp(ended_at, "ended_at")
        if ended_at < started_at or outcome not in OUTCOMES:
            raise InvalidTelemetry("invalid stage timing or outcome")
        findings = findings or {}
        if set(findings) - SEVERITIES:
            raise InvalidTelemetry("invalid finding severity")
        counts = [_count(findings.get(level, 0), f"finding_{level}") for level in ("low", "medium", "high")]
        self._conn().execute(
            """INSERT INTO staged_build_stage_events
               (user_id,build_id,sequence,role,tier,actual_model,started_at,ended_at,outcome,
                finding_low,finding_medium,finding_high) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id,build_id,sequence) DO UPDATE SET
                role=excluded.role,tier=excluded.tier,actual_model=excluded.actual_model,
                started_at=excluded.started_at,ended_at=excluded.ended_at,outcome=excluded.outcome,
                finding_low=excluded.finding_low,finding_medium=excluded.finding_medium,
                finding_high=excluded.finding_high""",
            [user_id, build_id, sequence, role, tier, actual_model, started_at, ended_at, outcome, *counts],
        )
        self.db._commit()

    def outcome(self, user_id, build_id, **values):
        allowed_outcomes = {"pass", "fail", "not_run", "unknown"}
        count_fields = ("repair_attempts", "extra_test_runs", "files_changed_after_review",
                        "lines_changed_after_review", "regression_count")
        expected = {"ended_at", "first_pass_success", *count_fields,
                    "ci_outcome", "merge_outcome", "deploy_outcome"}
        if set(values) != expected:
            raise InvalidTelemetry("outcome fields do not match the contract")
        ended_at = _timestamp(values["ended_at"], "ended_at")
        first_pass = values["first_pass_success"]
        if first_pass not in {True, False, None}:
            raise InvalidTelemetry("first_pass_success must be true, false, or unknown")
        counts = [_count(values[name], name) for name in count_fields]
        results = [values[name] for name in ("ci_outcome", "merge_outcome", "deploy_outcome")]
        if any(value not in allowed_outcomes for value in results):
            raise InvalidTelemetry("invalid final outcome")
        cur = self._conn().execute(
            """UPDATE staged_build_experiments SET ended_at=?,first_pass_success=?,
               repair_attempts=?,extra_test_runs=?,files_changed_after_review=?,
               lines_changed_after_review=?,regression_count=?,ci_outcome=?,merge_outcome=?,deploy_outcome=?
               WHERE user_id=? AND build_id=?""",
            [ended_at, None if first_pass is None else int(first_pass), *counts, *results, user_id, build_id],
        )
        if cur.rowcount != 1:
            raise InvalidTelemetry("experiment assignment does not exist")
        self.db._commit()

    def export(self, user_id):
        """Return task-level results and small aggregates, never handoff content."""
        conn = self._conn()
        rows = [dict(row) for row in conn.execute(
            """SELECT e.*, COALESCE(SUM(s.ended_at-s.started_at),0) AS stage_seconds,
                      COALESCE(SUM(s.finding_low),0) AS finding_low,
                      COALESCE(SUM(s.finding_medium),0) AS finding_medium,
                      COALESCE(SUM(s.finding_high),0) AS finding_high
               FROM staged_build_experiments e LEFT JOIN staged_build_stage_events s
               ON s.user_id=e.user_id AND s.build_id=e.build_id
               WHERE e.user_id=? GROUP BY e.user_id,e.build_id ORDER BY e.build_id""", [user_id]
        ).fetchall()]
        usage_rows = conn.execute(
            """SELECT u.build_id,
                      CASE WHEN COUNT(*)=(SELECT COUNT(*) FROM staged_build_stage_events s
                                          WHERE s.user_id=u.user_id AND s.build_id=u.build_id)
                             AND COUNT(u.input_tokens)=COUNT(*)
                             AND COUNT(u.cached_input_tokens)=COUNT(*)
                             AND COUNT(u.output_tokens)=COUNT(*)
                             AND COUNT(u.reasoning_tokens)=COUNT(*)
                           THEN 'complete' ELSE 'partial' END AS completeness,
                      CASE WHEN COUNT(*)=(SELECT COUNT(*) FROM staged_build_stage_events s
                                          WHERE s.user_id=u.user_id AND s.build_id=u.build_id)
                                  AND COUNT(u.input_tokens)=COUNT(*) THEN SUM(u.input_tokens) END AS input_tokens,
                      CASE WHEN COUNT(*)=(SELECT COUNT(*) FROM staged_build_stage_events s
                                          WHERE s.user_id=u.user_id AND s.build_id=u.build_id)
                                  AND COUNT(u.cached_input_tokens)=COUNT(*) THEN SUM(u.cached_input_tokens) END AS cached_input_tokens,
                      CASE WHEN COUNT(*)=(SELECT COUNT(*) FROM staged_build_stage_events s
                                          WHERE s.user_id=u.user_id AND s.build_id=u.build_id)
                                  AND COUNT(u.output_tokens)=COUNT(*) THEN SUM(u.output_tokens) END AS output_tokens,
                      CASE WHEN COUNT(*)=(SELECT COUNT(*) FROM staged_build_stage_events s
                                          WHERE s.user_id=u.user_id AND s.build_id=u.build_id)
                                  AND COUNT(u.reasoning_tokens)=COUNT(*) THEN SUM(u.reasoning_tokens) END AS reasoning_tokens
               FROM build_token_usage u
               WHERE u.user_id=? GROUP BY u.build_id""", [user_id]
        ).fetchall() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='build_token_usage'"
        ).fetchone() else []
        usage = {row["build_id"]: dict(row) for row in usage_rows}
        for row in rows:
            row["usage"] = usage.get(row["build_id"], {
                "completeness": "unknown", "input_tokens": None, "cached_input_tokens": None,
                "output_tokens": None, "reasoning_tokens": None,
            })
            row.pop("user_id", None)
        groups = []
        for assignment in sorted(ASSIGNMENTS):
            selected = [row for row in rows if row["assignment"] == assignment]
            groups.append({"assignment": assignment, "builds": len(selected),
                           "first_passes": sum(row["first_pass_success"] == 1 for row in selected),
                           "ci_passes": sum(row["ci_outcome"] == "pass" for row in selected),
                           "regressions": sum(row["regression_count"] for row in selected)})
        return {"tasks": rows, "aggregates": groups}
