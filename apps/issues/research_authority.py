"""Opt-in Studio owner decisions for the restricted research simulation.

Only a trusted server constructs this adapter. No production route installs it.
The companion has access to the sequence check only, never the owner methods.
"""

import json
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from . import routes
from .research_clearance import Decision, _scope
from .research_jobs import positive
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
"""

APPROVE = "Approve this simulation once"
DECLINE = "Keep it blocked"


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
        return self.studio.db.run_schema_once("studio_research_decisions", SCHEMA)

    def _owner(self, request):
        routes.admin(request)
        user = getattr(request.state, "current_user", None) or {}
        owner = routes._user_id()
        if (request.method != "POST" or not positive(owner) or not positive(user.get("id"))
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
        self.studio._conn()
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
            VALUES (?, ?, ?, ?) ON CONFLICT(owner, build) DO NOTHING
        """, (self.spec.owner, self.spec.build, self.binding, dependencies)).rowcount
        self.studio.db._commit()
        if inserted != 1:
            raise ValueError("Research job already reserved")
        question, context = self._prompt()
        saved = self.studio.ask(self.spec.report, question, [APPROVE, DECLINE], context=context)
        self._conn().execute("UPDATE studio_research_decisions SET question_id = ? WHERE binding = ?",
                             (saved["id"], self.binding))
        self.studio.db._commit()
        return saved["id"]

    def _matches(self, q):
        return (q and q["report_id"] == self.spec.report and q["options"] == [APPROVE, DECLINE]
                and (q["question"], q["context"]) == self._prompt())

    def answer(self, request, question_id, choice):
        """Called only from an authenticated owner action, outside ordinary build restart."""
        self._owner(request)
        row = self._row()
        if (not row or not positive(question_id) or row["question_id"] != question_id
                or choice not in (APPROVE, DECLINE) or not self._report()):
            raise ValueError("Invalid research decision")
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

    def _ready(self, row, report):
        if (report["status"] not in routes.STARTABLE or self.studio.pending_approvals(self.spec.report)
                or self._conn().execute("SELECT 1 FROM studio_questions WHERE report_id = ? AND answered_at IS NULL",
                                        (self.spec.report,)).fetchone()):
            return False
        current = report["after_json"]
        if current != row["dependencies"]:
            return False
        return all(self._conn().execute("""
            SELECT 1 FROM app_feedback_reports r WHERE r.id = ? AND r.user_id = ?
            AND r.status IN ('done', 'watching')
            AND NOT EXISTS (SELECT 1 FROM studio_deleted_reports WHERE report_id = r.id)
        """, (n, self.spec.owner)).fetchone() for n in json.loads(current))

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
            return Decision(spec, stage, "", True, False, self._ready(row, report), allow_registration=True)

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
