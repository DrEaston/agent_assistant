"""Studio's voluntary queue. Internal simulation only, no live dispatch adapter."""

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass

from core.chat.builds import voluntary_pick

_NO_WORKER = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_partner_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project INTEGER NOT NULL, share INTEGER NOT NULL, requester INTEGER NOT NULL,
    draft INTEGER NOT NULL, revision INTEGER NOT NULL, priority INTEGER NOT NULL,
    scope TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS studio_partner_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, job INTEGER NOT NULL,
    contributor INTEGER NOT NULL, device TEXT NOT NULL, provider TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('accepted','running','withdrawn','failed','done'))
);
CREATE UNIQUE INDEX IF NOT EXISTS studio_partner_active ON studio_partner_attempts(job)
    WHERE state IN ('accepted','running','done');
CREATE TABLE IF NOT EXISTS studio_partner_starts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, attempt INTEGER UNIQUE NOT NULL,
    day TEXT NOT NULL DEFAULT CURRENT_DATE
);
"""


@dataclass(frozen=True)
class ProjectPolicy:
    """Trusted configuration, never populated from a job request."""
    project: int
    commit: str
    files: tuple[str, ...]
    tools: tuple[str, ...]
    person_limit: int = 1
    project_limit: int = 1

    def scope(self):
        if (not re.fullmatch("[0-9a-f]{40}", self.commit)
                or not self.files or not self.tools
                or any(not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", f, re.ASCII)
                       or any(part in (".", "..", ".git") for part in f.lower().split("/"))
                       for f in self.files)
                or not set(self.tools) <= {"read", "edit", "test"}
                or any(type(n) is not int or n < 0 for n in (self.person_limit, self.project_limit))):
            raise ValueError("Invalid project policy")
        return json.dumps(dict(commit=self.commit, files=self.files, tools=self.tools))


@dataclass(frozen=True)
class SimulatedDevice:
    """Stand-in for a trusted local worker session. Never takes a credential."""
    owner: int
    device: str
    provider: str
    local_signed_in: bool = False
    paid_enabled: bool = False


class PartnerJobs:
    def __init__(self, space, policy):
        self.space = space
        self.policy = policy
        self.conn = space.db.run_schema_once("studio_partner_jobs", _SCHEMA)

    @contextmanager
    def _authorized(self, worker=_NO_WORKER):
        db = self.space.db
        with db._write_lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.space.permissions()
                if self.policy.project != self.space.project_id:
                    raise PermissionError
                if worker is not _NO_WORKER and (
                    not isinstance(worker, SimulatedDevice)
                    or type(worker.owner) is not int or worker.owner != self.space.actor
                    or not re.fullmatch("[a-z0-9-]{1,64}", worker.device)
                    or worker.provider not in ("codex", "claude")
                ):
                    raise PermissionError
                yield
                db._commit()
            except BaseException:
                self.conn.rollback()
                raise

    def request(self, draft, revision):
        with self._authorized():
            row = self.conn.execute("""
                INSERT INTO studio_partner_jobs(project, share, requester, draft, revision, priority, scope)
                SELECT p.id, i.share_id, ?, i.id, i.revision, coalesce(p.priority_score, 1), ?
                FROM studio_shared_items i JOIN projects p ON p.id=?
                WHERE i.id=? AND i.share_id=? AND i.kind='draft' AND i.revision=?
                RETURNING id
            """, (self.space.actor, self.policy.scope(), self.policy.project, draft,
                  self.space.share_id, revision)).fetchone()
            if not row:
                raise PermissionError
            return row[0]

    def _jobs(self):
        return self.conn.execute("""
            SELECT j.*, i.body, a.id AS attempt, a.contributor, a.device, a.provider, a.state
            FROM studio_partner_jobs j JOIN studio_shared_items i
              ON i.id=j.draft AND i.share_id=j.share AND i.revision=j.revision
            LEFT JOIN studio_partner_attempts a ON a.job=j.id AND a.state IN ('accepted','running','done')
            WHERE j.share=? AND j.project=? AND j.scope=? ORDER BY j.id
        """, (self.space.share_id, self.policy.project, self.policy.scope())).fetchall()

    def pending(self):
        with self._authorized():
            return [dict(j) for j in self._jobs() if j["state"] is None]

    def accept(self, job, worker):
        with self._authorized(worker):
            if not any(j["id"] == job and j["state"] is None for j in self._jobs()):
                raise PermissionError
            return self.conn.execute("""
                INSERT INTO studio_partner_attempts(job, contributor, device, provider, state)
                VALUES (?,?,?,?,'accepted')
            """, (job, worker.owner, worker.device, worker.provider)).lastrowid

    @staticmethod
    def _matches(job, worker):
        return (job["contributor"], job["device"], job["provider"]) == (
            worker.owner, worker.device, worker.provider)

    def claim(self, worker):
        with self._authorized(worker):
            candidates = [j for j in self._jobs()
                          if j["state"] == "accepted" and self._matches(j, worker)]
            if not candidates:
                return None
            starts = self.conn.execute("""
                SELECT j.project, j.priority, j.requester, a.contributor, s.day=CURRENT_DATE AS today
                FROM studio_partner_starts s JOIN studio_partner_attempts a ON a.id=s.attempt
                JOIN studio_partner_jobs j ON j.id=a.job
                WHERE s.day=CURRENT_DATE OR j.project=? ORDER BY s.id
            """, (self.policy.project,))
            job = voluntary_pick(candidates, starts, self.policy.person_limit, self.policy.project_limit)
            if job is None:
                return None
            if worker.local_signed_in is not True or worker.paid_enabled is not False:
                self._set(job["attempt"], "failed")
                return None
            self._set(job["attempt"], "running")
            self.conn.execute("INSERT INTO studio_partner_starts(attempt) VALUES (?)", (job["attempt"],))
            return dict(job, state="running", scope=json.loads(job["scope"]))

    def _set(self, attempt, state):
        self.conn.execute("UPDATE studio_partner_attempts SET state=? WHERE id=?", (state, attempt))

    def withdraw(self, attempt, worker):
        # Withdrawal must still work after a draft or policy changes.
        with self._authorized(worker):
            row = self.conn.execute("""
                SELECT a.* FROM studio_partner_attempts a JOIN studio_partner_jobs j ON j.id=a.job
                WHERE j.share=? AND j.project=? AND a.id=? AND a.state IN ('accepted','running')
            """, (self.space.share_id, self.policy.project, attempt)).fetchone()
            if not row or not self._matches(row, worker):
                raise PermissionError
            self._set(attempt, "withdrawn")

    def finish(self, attempt, worker, *, success):
        with self._authorized(worker):
            if not any(j["attempt"] == attempt and j["state"] == "running"
                       and self._matches(j, worker) for j in self._jobs()):
                raise PermissionError
            ok = success is True and worker.local_signed_in is True and worker.paid_enabled is False
            self._set(attempt, "done" if ok else "failed")
