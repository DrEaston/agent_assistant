"""Opt-in Studio owner decisions for the restricted research simulation.

Only a trusted server constructs this adapter. No production route installs it.
The companion has access to the sequence check only, never the owner methods.
"""

import json
import secrets
from contextlib import ExitStack
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from . import routes, store
from .research_clearance import Decision, _scope
from .research_jobs import STAGES, positive
from .research_sequence import NAMES, SharedSequence


SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_research_decisions (
    owner INTEGER NOT NULL,
    build INTEGER NOT NULL,
    binding TEXT NOT NULL,
    question_id INTEGER UNIQUE,
    dependencies TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (owner, build)
);
CREATE TABLE IF NOT EXISTS studio_research_edits (
    report_id INTEGER PRIMARY KEY,
    token TEXT NOT NULL
);
-- Protect even a withdrawal whose shared acknowledgement may have been lost.
CREATE VIEW IF NOT EXISTS studio_research_protected AS
    SELECT d.owner, d.build, d.binding, j.value AS report_id
    FROM studio_research_decisions d, json_each(d.dependencies) j
    WHERE d.state != 'pending';

-- A membership reservation alone never permits a write. The trusted writer
-- inserts this row only after closing admission on every dependent sequence.
-- The update and removal are part of that same SQLite statement, so no other
-- writer can borrow the permission, even on the shared connection.
CREATE TABLE IF NOT EXISTS studio_research_writes (
    report_id INTEGER PRIMARY KEY,
    token TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS studio_research_write_status
AFTER INSERT ON studio_research_writes
BEGIN
    SELECT RAISE(ABORT, 'Stale research edit') WHERE NOT EXISTS (
        SELECT 1 FROM studio_research_edits WHERE report_id = NEW.report_id AND token = NEW.token
    );
    UPDATE app_feedback_reports SET status = NEW.status, updated_at = CURRENT_TIMESTAMP
        WHERE id = NEW.report_id;
    DELETE FROM studio_research_writes WHERE report_id = NEW.report_id;
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_status
BEFORE UPDATE OF status ON app_feedback_reports
WHEN EXISTS (SELECT 1 FROM studio_research_protected WHERE report_id = OLD.id)
 AND NOT EXISTS (SELECT 1 FROM studio_research_writes WHERE report_id = OLD.id AND status = NEW.status)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite');
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_delete
BEFORE INSERT ON studio_deleted_reports
WHEN EXISTS (SELECT 1 FROM studio_research_protected WHERE report_id = NEW.report_id)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite');
END;
-- SQLite REPLACE can skip delete triggers. Reject the replacement itself.
CREATE TRIGGER IF NOT EXISTS studio_research_guard_replace
AFTER INSERT ON app_feedback_reports
WHEN EXISTS (SELECT 1 FROM studio_research_protected WHERE report_id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite');
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_remove
BEFORE DELETE ON app_feedback_reports
WHEN EXISTS (SELECT 1 FROM studio_research_protected WHERE report_id = OLD.id)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite');
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_owner
BEFORE UPDATE OF user_id, id ON app_feedback_reports
WHEN (NEW.user_id IS NOT OLD.user_id OR NEW.id IS NOT OLD.id)
 AND EXISTS (SELECT 1 FROM studio_research_protected WHERE report_id = OLD.id)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite');
END;
CREATE VIEW IF NOT EXISTS studio_research_orders AS
    SELECT q.report_id, d.dependencies FROM studio_research_decisions d
    JOIN studio_questions q ON q.id = d.question_id WHERE d.state != 'pending';
CREATE TRIGGER IF NOT EXISTS studio_research_guard_order
BEFORE INSERT ON studio_report_order
WHEN EXISTS (SELECT 1 FROM studio_research_orders
             WHERE report_id = NEW.report_id AND dependencies IS NOT NEW.after_json)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite list');
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_reorder
BEFORE UPDATE OF after_json, report_id ON studio_report_order
WHEN EXISTS (SELECT 1 FROM studio_research_orders
             WHERE report_id IN (OLD.report_id, NEW.report_id)
               AND (NEW.report_id IS NOT OLD.report_id OR dependencies IS NOT NEW.after_json))
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite list');
END;
CREATE TRIGGER IF NOT EXISTS studio_research_guard_unorder
BEFORE DELETE ON studio_report_order
WHEN EXISTS (SELECT 1 FROM studio_research_orders WHERE report_id = OLD.report_id)
BEGIN
    SELECT RAISE(ABORT, 'Protected research prerequisite list');
END;
"""

APPROVE = "Approve this simulation once"
DECLINE = "Keep it blocked"


def install_simulation(app, authority, origin):
    """Install both halves on the same test app. No production configuration."""
    app.include_router(owner_router(authority, origin))
    app.state.research_simulation = authority
    authority.bind_status_writer()


def owner_router(authority, origin):
    """Opt-in for a single server-selected simulation behind Studio sign-in."""
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or origin != f"https://{parsed.netloc}"):
        raise ValueError("Expected a trusted HTTPS origin")
    router = APIRouter()

    @router.post(routes.BASE + "/research/{question_id}/{action}")
    def decide(request: Request, question_id: int, action: str):
        if (request.headers.getlist("origin") != [origin]
                or request.headers.getlist("x-research-binding") != [authority.binding]):
            raise HTTPException(403, "Invalid research request")
        try:
            authority._owner(request)
            row = authority._row()
            if not row or row["question_id"] != question_id:
                raise HTTPException(404, "Unknown research question")
            if action == "withdraw":
                committed = authority.revoke(request)
                return {"withdrawn": True, "launch_pending_exit": committed}
            if action not in ("approve", "decline"):
                raise HTTPException(404, "Unknown research action")
            authority.answer(request, question_id, APPROVE if action == "approve" else DECLINE)
            return {"recorded": action}
        except PermissionError:
            raise HTTPException(403, "Owner required") from None
        except ValueError:
            raise HTTPException(409, "Research decision changed") from None
        except OSError:
            raise HTTPException(503, "Decision unconfirmed. Retry the same action.") from None

    return router


class StudioAuthority:
    def __init__(self, studio, bucket, spec):
        self.studio = studio
        self.spec = spec
        self.binding = _scope(spec, NAMES[0], "")
        self.sequence = SharedSequence(bucket, self.lookup)

    def _conn(self):
        self.studio._conn()  # The opt-in triggers reference Studio's tables.
        return self.studio.db.run_schema_once("studio_research_decisions", SCHEMA)

    def _owner(self, request, *, method="POST"):
        routes.admin(request)
        user = getattr(request.state, "current_user", None) or {}
        owner = routes._user_id()
        if (request.method != method or not positive(owner) or not positive(user.get("id"))
                or owner != self.spec.owner or user["id"] != owner
                or user.get("role") != "admin" or user.get("status") != "active"):
            raise PermissionError("Research decision requires the signed-in owner")

    def _report(self):
        spec = self.spec
        return self._conn().execute("""
            SELECT r.status, CASE WHEN o.report_id IS NULL THEN '[]' ELSE o.after_json END AS after_json
            FROM app_feedback_reports r
            JOIN projects p ON p.id = r.destination_project_id AND p.user_id = r.user_id
            JOIN users u ON u.id = r.user_id
            LEFT JOIN studio_report_order o ON o.report_id = r.id
            WHERE r.id = ? AND r.user_id = ? AND p.id = ? AND p.status = 'active'
              AND u.role = 'admin' AND u.status = 'active'
              AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id = r.id)
        """, (spec.report, spec.owner, spec.project)).fetchone()

    def _row(self):
        return self._conn().execute("""
            SELECT * FROM studio_research_decisions WHERE owner = ? AND build = ? AND binding = ?
        """, (self.spec.owner, self.spec.build, self.binding)).fetchone()

    def _prompt(self):
        spec = self.spec
        return (f"Allow one simulation for project #{spec.project}, report #{spec.report}, job #{spec.build}?",
                "This tests preparation, training and evaluation using sample data only. "
                f"It cannot run real training. Exact job reference {self.binding}.")

    def ask(self):
        """Trusted provisioning only. Never infer permission from an existing question."""
        report = self._report()
        if not report or report["status"] not in routes.STARTABLE:
            raise ValueError("Research job unavailable")
        dependencies = report["after_json"]
        if type(dependencies) is not str:
            raise ValueError("Missing research prerequisites")
        after = json.loads(dependencies)
        if type(after) is not list or not all(positive(n) and n != self.spec.report for n in after):
            raise ValueError("Invalid research prerequisites")
        _, approved, _, revoked = self.sequence.authority_snapshot(self.spec)
        if approved or revoked:
            raise ValueError("Research decision already made")
        # Reserve the job before posting. An interrupted provision with no
        # question ID needs reconciliation, never a second automatic question.
        inserted = self._conn().execute("""
            INSERT INTO studio_research_decisions(owner, build, binding, dependencies)
            SELECT ?, ?, ?, ? WHERE NOT EXISTS (
                SELECT 1 FROM studio_research_edits e JOIN json_each(?) d ON d.value = e.report_id
            ) ON CONFLICT(owner, build) DO NOTHING
        """, (self.spec.owner, self.spec.build, self.binding, dependencies, dependencies)).rowcount
        self.studio.db._commit()
        if inserted != 1:
            raise ValueError("Research job already reserved or prerequisite being edited")
        question, context = self._prompt()
        saved = self.studio.ask(self.spec.report, question, [APPROVE, DECLINE], context=context)
        self._conn().execute("UPDATE studio_research_decisions SET question_id = ? WHERE binding = ?",
                             (saved["id"], self.binding))
        self.studio.db._commit()
        return saved["id"]

    def _matches(self, q):
        return (q and q["report_id"] == self.spec.report and q["options"] == [APPROVE, DECLINE]
                and (q["question"], q["context"]) == self._prompt())

    def _dependency(self, number):
        return self._conn().execute("""
            SELECT r.status FROM app_feedback_reports r WHERE r.id = ? AND r.user_id = ?
            AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id = r.id)
        """, (number, self.spec.owner)).fetchone()

    def _dependencies(self, row, report):
        if row["dependencies"] != report["after_json"]:
            return None
        after = json.loads(row["dependencies"])
        if type(after) is not list or not all(positive(n) and n != self.spec.report for n in after):
            return None
        result = []
        for number in after:
            dep = self._dependency(number)
            result.append(dict(number=number if dep else None,
                               ready=bool(dep and dep["status"] in ("done", "watching"))))
        return result

    def now(self, request):
        """Read-only owner projection. A launch commitment is not proof of a process."""
        self._owner(request, method="GET")
        spec = self.spec
        if not self._report() or not self._row():
            return None
        try:
            approved, met, revoked, states = self.sequence.progress(spec)
        except (ValueError, OSError):
            approved = met = revoked = False
            states = None

        # The report or its owner could have changed during the storage read.
        report, row = self._report(), self._row()
        if not report or not row or not positive(row["question_id"]):
            return None
        question = self.studio.question(row["question_id"])
        if not self._matches(question):
            return None
        dependencies = self._dependencies(row, report)

        actions = []
        finished = states == ("completed",) * len(STAGES)
        if states is None:
            status = "Status unknown. Studio could not verify this job."
            actions = [("withdraw", "Withdraw permission")]
        elif revoked:
            status = ("Simulation declined. No launches allowed." if question["answer"] == DECLINE
                      else "Permission withdrawn. No further launches.")
        elif row["state"] == "revoked":
            status = "Withdrawal unconfirmed. Retry to block further launches."
            actions = [("withdraw", "Retry withdrawal")]
        elif row["state"] == "pending" and question["open"] and not approved:
            status = "Allow one simulation using sample data?"
            if dependencies is not None and all(dep["number"] for dep in dependencies):
                actions.append(("approve", APPROVE))
            else:
                status = "Blocked. The prerequisites changed or are unavailable."
            actions.append(("decline", DECLINE))
        elif (row["state"] != "approved" or question["open"]
              or question["answered_by"] != "curtis" or question["answer"] != APPROVE):
            status = "Blocked. Studio could not verify a direct approval."
            actions = [("withdraw", "Withdraw permission")]
        elif finished:
            status = "Simulation complete. Results stay on the paired computer."
        elif states and states[-1] in ("failed", "cancelled", "checkpointed"):
            status = "Stopped. No automatic restart."
        else:
            if dependencies is None:
                status = "Blocked. The prerequisites changed."
            elif not self._reports_ready(report, dependencies):
                status = "Blocked. Waiting for report prerequisites or approvals."
            elif not approved or not met:
                status = "Approval saved. The shared check is unconfirmed."
                actions.append(("approve", "Retry confirmation"))
            else:
                status = "Approved for simulation. Each stage still requires local checks."
            actions.append(("withdraw", "Withdraw permission"))

        stages = []
        for index, (name, lane, _, _) in enumerate(STAGES):
            state = "unknown" if states is None else "not started"
            if states and index < len(states):
                state = states[index]
            stages.append(dict(name=name, lane=lane.upper(), state=state))
        return dict(build=spec.build, project=spec.project, report=spec.report,
                    dependencies=dependencies or [], stages=stages, status=status, actions=actions,
                    question=row["question_id"], binding=self.binding)

    def answer(self, request, question_id, choice):
        """Called only from an authenticated owner action, outside ordinary build restart."""
        self._owner(request)
        row = self._row()
        report = self._report()
        if (not row or not positive(question_id) or row["question_id"] != question_id
                or choice not in (APPROVE, DECLINE) or not report):
            raise ValueError("Invalid research decision")
        if choice == APPROVE:
            dependencies = self._dependencies(row, report)
            if dependencies is None or not all(dep["number"] for dep in dependencies):
                raise ValueError("Research prerequisites changed")
        question = self.studio.question(question_id)
        if not self._matches(question):
            raise ValueError("Invalid research question")
        state = "approved" if choice == APPROVE else "revoked"
        if row["state"] != "pending":
            # Only resume a durable direct decision, never promote an ordinary answer.
            if (row["state"] != state or question["open"] or question["answered_by"] != "curtis"
                    or question["answer"] != choice):
                raise ValueError("Research decision changed")
            self._confirm(state)
            return
        # Studio accepts just one answer. A relayed answer or a crash before
        # the conditional update below can never be promoted by a later sync.
        self.studio.answer(question_id, choice, by="curtis")
        changed = self._conn().execute("""
            UPDATE studio_research_decisions SET state = ?
            WHERE question_id = ? AND binding = ? AND state = 'pending'
        """, (state, question_id, self.binding)).rowcount
        self.studio.db._commit()
        if changed != 1:
            raise ValueError("Research decision changed")
        self._confirm(state)

    def _confirm(self, state):
        self.sync()
        _, approved, _, revoked = self.sequence.authority_snapshot(self.spec)
        row = self._row()
        confirmed = approved and not revoked if state == "approved" else revoked
        if not row or row["state"] != state or not confirmed:
            raise ValueError("Research decision changed")

    def revoke(self, request):
        """Do not acknowledge withdrawal until the shared launch fence is durable."""
        self._owner(request)
        if not self._row():
            raise ValueError("Unknown research decision")
        self._conn().execute("UPDATE studio_research_decisions SET state = 'revoked' WHERE binding = ?",
                             (self.binding,))
        self.studio.db._commit()
        return self.sequence.revoke(self.spec)

    def _reports_ready(self, report, dependencies):
        if (report["status"] not in routes.STARTABLE or self.studio.pending_approvals(self.spec.report)
                or self._conn().execute("SELECT 1 FROM studio_questions WHERE report_id = ? AND answered_at IS NULL",
                                        (self.spec.report,)).fetchone()):
            return False
        return dependencies is not None and all(dep["ready"] for dep in dependencies)

    def lookup(self, owner, device, build, stage):
        spec = self.spec
        if (not positive(owner) or not positive(build) or stage not in NAMES
                or (owner, device, build) != (spec.owner, spec.device, spec.build)):
            return None
        row = self._row()
        report = self._report()
        if not row or not report:
            return None
        if row["state"] == "revoked":
            return Decision(spec, stage, "", False, True, False, allow_revoked_exit=True)
        q = self.studio.question(row["question_id"])
        if (row["state"] == "approved" and self._matches(q) and not q["open"]
                and q["answered_by"] == "curtis" and q["answer"] == APPROVE):
            ready = self._reports_ready(report, self._dependencies(row, report))
            return Decision(spec, stage, "", True, False, ready, allow_registration=True)

    def _check_prerequisite(self, number):
        row, report = self._row(), self._report()
        deps = self._dependencies(row, report) if row and report else None
        if (not deps or row["state"] != "approved"
                or not any(dep["number"] == number for dep in deps)):
            raise ValueError("Unknown research prerequisite")

    def bind_status_writer(self, *peers):
        """Route ordinary status edits on this simulation's store through the shared fences."""
        jobs = (self, *peers)

        def route(number, status, note, internal_transition):
            rows = self._conn().execute("""
                SELECT owner, build, binding FROM studio_research_protected WHERE report_id = ?
            """, (number,))
            keys = {(r["owner"], r["build"], r["binding"]) for r in rows}
            if not keys:
                return None  # A concurrent approval is still covered by the database trigger.
            matched = [job for job in jobs if (job.spec.owner, job.spec.build, job.binding) in keys]
            if not matched:
                raise store.Invalid("The simulation for this prerequisite is unavailable.")
            try:
                return matched[0].set_prerequisite_status(
                    number, status, peers=matched[1:], note=note, internal_transition=internal_transition)
            except (ValueError, OSError) as exc:
                raise store.Invalid("Studio could not confirm this prerequisite change. Check the simulation.") from exc

        self.studio.research_status_writer = route

    def set_prerequisite_status(self, number, status, *, peers=(), note="", internal_transition=False):
        """Trusted fixture writer. Require every dependent job on the same Studio store."""
        jobs = (self, *peers)
        if (not positive(number) or status not in store.STATUSES
                or any(job.studio.db is not self.studio.db or job.spec.owner != self.spec.owner
                       or job.sequence.bucket is not self.sequence.bucket for job in jobs)):
            raise ValueError("Unknown research prerequisite")
        self._check_prerequisite(number)
        # Serialize membership with ask() before enumerating jobs. Do not hold
        # a database transaction across storage requests or Studio commits.
        token = secrets.token_hex(16)
        claimed = self._conn().execute("""
            INSERT INTO studio_research_edits VALUES (?, ?) ON CONFLICT DO NOTHING
        """, (number, token)).rowcount
        self.studio.db._commit()
        if not claimed:
            raise ValueError("Research prerequisite busy")
        uncertain = False
        try:
            rows = self._conn().execute("""
                SELECT owner, build, binding FROM studio_research_decisions
                WHERE EXISTS (SELECT 1 FROM json_each(dependencies) WHERE value = ?)
            """, (number,))
            expected = {(r["owner"], r["build"], r["binding"]) for r in rows}
            if len(expected) != len(jobs) or expected != {
                (job.spec.owner, job.spec.build, job.binding) for job in jobs
            }:
                raise ValueError("Incomplete research job list")
            with ExitStack() as fences:
                try:
                    for job in sorted(jobs, key=lambda item: item.spec.build):
                        job._check_prerequisite(number)
                        fences.enter_context(job.sequence.dependency_edit(job.spec))
                except Exception:
                    # No mutation yet. Release known tokens, leaving readiness false.
                    fences.close()
                    raise
                uncertain = True
                result = self.studio._save_status(number, status, note, internal_transition, research_token=token)
                saved = self._dependency(number)
                if result["status_unchanged"] or not saved or saved["status"] != status:
                    raise ValueError("Unconfirmed research prerequisite")
                uncertain = False
        finally:
            if not uncertain:
                self._conn().execute("DELETE FROM studio_research_edits WHERE report_id = ? AND token = ?",
                                     (number, token))
                self.studio.db._commit()
        for job in jobs:
            job.sync()
        return result

    def sync(self):
        """Re-evaluate after each generation read, including on recovery from a lost reply."""
        spec = self.spec
        for _ in range(2):  # Approval and prerequisites are separate conditional writes.
            generation, approved, met, revoked = self.sequence.authority_snapshot(spec)
            if revoked:
                return
            decision = self.lookup(spec.owner, spec.device, spec.build, NAMES[0])
            if decision and decision.revoked:
                self.sequence.revoke(spec)
                return
            if decision and not approved:
                self.sequence.record_approval(spec, generation)
                continue
            ready = decision is not None and decision.dependencies_met
            if approved and met != ready:
                self.sequence.record_dependencies(spec, generation, met=ready)
            return
