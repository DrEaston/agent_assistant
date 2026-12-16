"""Research and review records for Assistant projects (Studio #203 phase 2, docs/research_lanes_plan.md).

A research task is an information request (#206) with task_kind "research", keyed to one project action so the
same action is never researched twice. A research worker claims it and sends a finding: every claim carries its
source, the date it was read, a provenance label and a confidence, plus the uncertainty and the cost. A different
worker reviews the finding: it re-checks claims at their source, runs a counter-search, checks the project's
constraints, and gives a disposition. Only an accepted finding becomes a project note; "revise" sends the task back
once and parks it the second time; "reject" records it and stops.

Storage and rules only, no AI; research_connector.py gives workers the tools (phase 3). Nothing here starts a build, edits a repository,
buys anything or contacts anyone. Tables are the #206 ones, added to; everything is scoped to the signed-in user.
"""

import hashlib
import json
import re

from .info_requests import MAX_RESPONSE_SECONDS, PROVENANCE, InfoRequests
from .store import Invalid, Refused, _clean, _evidence, _role

DISPOSITIONS = ("accept", "revise", "reject")
CONFIDENCE = ("high", "medium", "low")
HOLDS = ("yes", "partly", "no")
MIN_RECHECKS = 3  # or every claim, when there are fewer
MAX_REVISIONS = 2  # the second "revise" parks the task for him
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DAY = 24 * 3600
# Budgets (docs/research_lanes_plan.md, "Budgets"). Workers can't raise them: they're set here, in code.
TASK_CAP = {"tool_calls": 60, "minutes": 45}  # one finding; over it, the task is parked for him
PROJECT_DAILY_CAP = {"tool_calls": 150, "minutes": 120}  # findings and reviews on one project, last 24 hours
LANE_DAILY_CAP = {"tool_calls": 400, "minutes": 360}  # the whole research lane, last 24 hours


def task_key(project_id, action):
    """One key per project action: the same action asked again (any sender, any spacing or case) is the same task."""
    words = " ".join(str(action or "").lower().split())
    if not words:
        raise Invalid("A research task names the project action it answers.")
    return f"project:{int(project_id)}:action:" + hashlib.sha256(words.encode()).hexdigest()[:24]


def _cost(cost):
    """Tool calls and minutes are required; credit is optional. Non-negative numbers only."""
    if not isinstance(cost, dict):
        raise Invalid("Record the cost: {tool_calls, minutes} (credit_usd if known).")
    out = {}
    for name, required in (("tool_calls", True), ("minutes", True), ("credit_usd", False)):
        value = cost.get(name)
        if value in (None, ""):
            if required:
                raise Invalid(f"The cost needs {name}.")
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise Invalid(f"Cost {name} should be a number.") from None
        if value < 0:
            raise Invalid(f"Cost {name} can't be negative.")
        out[name] = int(value) if name == "tool_calls" else round(value, 2)
    return out


def _claims(claims):
    if not isinstance(claims, list) or not claims:
        raise Invalid("A finding lists its claims: [{text, source, read_on, label, confidence}].")
    out = []
    for item in claims[:30]:
        if not isinstance(item, dict):
            raise Invalid("Each claim is {text, source, read_on, label, confidence}.")
        text = _clean(item.get("text"), 1000)
        label = str(item.get("label") or "").strip().lower()
        source = _clean(item.get("source"), 500)
        read_on = _clean(item.get("read_on"), 10)
        confidence = str(item.get("confidence") or "").strip().lower()
        if not text or label not in PROVENANCE:
            raise Invalid(f"Each claim needs text and a label: {', '.join(PROVENANCE)}.")
        if not source:
            raise Invalid("Each claim names its source (a link, or 'project notes' for his own words).")
        if not DATE.match(read_on):
            raise Invalid("Each claim gives the date its source was read, as YYYY-MM-DD.")
        if confidence not in CONFIDENCE:
            raise Invalid(f"Each claim gives a confidence: {', '.join(CONFIDENCE)}.")
        out.append({"text": text, "label": label, "source": source, "read_on": read_on, "confidence": confidence})
    return out


class ResearchRecords:
    """Research tasks, findings and independent reviews on top of the #206 request store."""

    def __init__(self, requests: InfoRequests, task_cap=None, project_cap=None, lane_cap=None):
        self.requests = requests
        self.db = requests.db
        self.task_cap = dict(task_cap or TASK_CAP)
        self.project_cap = dict(project_cap or PROJECT_DAILY_CAP)
        self.lane_cap = dict(lane_cap or LANE_DAILY_CAP)

    def _conn(self):
        return self.requests._conn()

    def _task(self, request_id):
        request = self.requests.get_or_fail(request_id)
        if request.get("task_kind") != "research":
            raise Invalid(f"Request {request['id']} isn't a research task.")
        return request

    # Tasks ----------------------------------------------------------------------------------------------------------

    def create_task(self, sender_role, project_id, action, question="", target_role="duet", context="",
                    sources=None, sender_id="", response_seconds=None, needs_him=False):
        """Returns (task, created). A task already filed for the same project action is returned, whoever filed it
        and whatever became of it, so an action is never researched twice."""
        sender_role = _role(sender_role)
        if needs_him:
            raise Invalid("This needs Curtis (his car, accounts, a call, a purchase or a measurement), so it's a "
                          "question for him, not a research task.")
        key = task_key(project_id, action)
        existing = self._conn().execute(
            "SELECT id FROM info_requests WHERE user_id=? AND task_key=? AND task_kind='research' ORDER BY id LIMIT 1",
            (self.requests._user(), key)).fetchone()
        if existing:
            return self.requests.get(existing["id"]), False
        question = _clean(question, 4000) or _clean(action, 4000)
        request, created = self.requests.create(
            sender_role, project_id, question, target_role=target_role, context=context, sources=sources,
            response_seconds=response_seconds or MAX_RESPONSE_SECONDS,  # a week: caps may hold it back a day
            dedup_key="research-" + key, sender_id=sender_id)
        if created:
            self._conn().execute("UPDATE info_requests SET task_kind='research', task_key=? WHERE id=?",
                                 (key, request["id"]))
            self.requests._event(request["id"], "research_task", by_role=sender_role, by_id=sender_id,
                                 note=_clean(action, 300))
            self.db._commit()
        return self.requests.get(request["id"]), created

    def claim_task(self, request_id, role, worker_id, lease_seconds=None):
        """Claim a research task for a lease, unless the lane's or the project's daily cap is reached."""
        request = self._task(request_id)
        worker_id = _clean(worker_id, 100)
        if not worker_id:
            raise Invalid("Claim with your worker_id, so a different worker can review your finding.")
        if request["status"] == "claimed":
            return self.requests.claim(request["id"], role, worker_id, lease_seconds)
        self._check_caps(request["project_id"])
        return self.requests.claim(request["id"], role, worker_id, lease_seconds)

    def release_task(self, request_id, role, worker_id, reason):
        """Give a claimed task back. It counts as a failure: the second one parks the task with its reason."""
        self._task(request_id)
        return self.requests.close(request_id, role, reason, worker_id=worker_id, release=True)

    # Budgets --------------------------------------------------------------------------------------------------------

    def spent(self, project_id=None, since=None):
        """Tool calls, minutes and credit recorded on findings and reviews since `since` (default: last 24 hours)."""
        since = self.requests.clock() - DAY if since is None else since
        where, values = "r.user_id=? AND r.task_kind='research'", [self.requests._user()]
        if project_id is not None:
            where += " AND r.project_id=?"
            values.append(int(project_id))
        conn = self._conn()
        rows = list(conn.execute(
            f"SELECT s.cost FROM info_responses s JOIN info_requests r ON r.id=s.request_id WHERE {where} "
            "AND s.created_at>=?", values + [since]))
        rows += list(conn.execute(
            f"SELECT v.cost FROM info_reviews v JOIN info_requests r ON r.id=v.request_id WHERE {where} "
            "AND v.created_at>=?", values + [since]))
        total = {"tool_calls": 0, "minutes": 0.0, "credit_usd": 0.0}
        for row in rows:
            cost = json.loads(row["cost"] or "{}")
            for name in total:
                total[name] += cost.get(name) or 0
        total["minutes"] = round(total["minutes"], 2)
        total["credit_usd"] = round(total["credit_usd"], 2)
        return total

    @staticmethod
    def _over(spent, cap):
        return [name for name, limit in cap.items() if spent.get(name, 0) >= limit]

    def _check_caps(self, project_id):
        over = self._over(self.spent(), self.lane_cap)
        if over:
            raise Refused(f"The research lane's daily cap is reached ({', '.join(over)}); it stops until tomorrow.")
        over = self._over(self.spent(project_id), self.project_cap)
        if over:
            raise Refused(f"Project {project_id}'s daily research cap is reached ({', '.join(over)}).")

    # Findings -------------------------------------------------------------------------------------------------------

    def submit_finding(self, request_id, role, worker_id, summary, claims, uncertainty, cost, open_questions=None):
        """The researcher holding the claim sends one finding. It waits for review; no project note yet."""
        request = self._task(request_id)
        role = _role(role)
        worker_id = _clean(worker_id, 100)
        if not worker_id:
            raise Invalid("A finding names the worker that did the research (worker_id).")
        if request["status"] != "claimed" or (request["claimant_role"], request["claimant_id"]) != (role, worker_id):
            raise Refused("Claim the research task before sending a finding.")
        summary = _clean(summary, 6000)
        uncertainty = _clean(uncertainty, 1000)
        if not summary:
            raise Invalid("A finding needs a summary of what was found.")
        if not uncertainty:
            raise Invalid("A finding says what is uncertain or unchecked (uncertainty).")
        claims = _claims(claims)
        cost = _cost(cost)
        questions = _evidence(open_questions)
        sources = sorted({c["source"] for c in claims})[:20]
        cur = self._conn().execute(
            "INSERT INTO info_responses (request_id,responder_role,responder_id,kind,answer,limitations,sources,"
            "statements,note_recorded,cost,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (request["id"], role, worker_id, "answer", summary, uncertainty, json.dumps(sources), json.dumps(claims),
             0, json.dumps(dict(cost, open_questions=questions)), self.requests.clock()))
        over = [name for name, limit in self.task_cap.items() if cost.get(name, 0) > limit]
        if over:
            # Recorded so the cost counts, but not reviewed: a task that ran past its cap waits for him.
            self.requests._move(request, "parked", "over_cap", role, worker_id,
                                f"finding #{cur.lastrowid} ran over the task cap ({', '.join(over)})",
                                claimant_role="", claimant_id="", lease_until=None, closed_at=self.requests.clock(),
                                close_reason=f"over the task cap ({', '.join(over)})")
        else:
            self.requests._move(request, "in_review", "finding", role, worker_id, f"finding #{cur.lastrowid}",
                                claimant_role="", claimant_id="", lease_until=None)
        self.db._commit()
        return self.read(request["id"])

    def _latest_finding(self, request_id):
        row = self._conn().execute("SELECT * FROM info_responses WHERE request_id=? ORDER BY id DESC LIMIT 1",
                                   (request_id,)).fetchone()
        if not row:
            raise Invalid("This research task has no finding to review.")
        out = dict(row)
        for key in ("sources", "statements"):
            out[key] = json.loads(out.get(key) or "[]")
        out["cost"] = json.loads(out.get("cost") or "{}")
        return out

    # Reviews --------------------------------------------------------------------------------------------------------

    def review(self, request_id, role, worker_id, disposition, reason, rechecks, counter_search,
               constraints_checked, cost):
        """An independent review of the latest finding. The reviewer may not be the worker that researched it."""
        request = self._task(request_id)
        role = _role(role)
        worker_id = _clean(worker_id, 100)
        if not worker_id:
            raise Invalid("A review names the reviewing worker (worker_id).")
        if request["status"] != "in_review":
            raise Invalid(f"This research task is {request['status']}, not waiting for review.")
        finding = self._latest_finding(request["id"])
        if (finding["responder_role"], finding["responder_id"]) == (role, worker_id):
            raise Refused("A worker can't review its own finding; another worker reviews it.")
        over = self._over(self.spent(), self.lane_cap)
        if over:
            raise Refused(f"The research lane's daily cap is reached ({', '.join(over)}); review tomorrow.")
        disposition = str(disposition or "").strip().lower()
        if disposition not in DISPOSITIONS:
            raise Invalid(f"Disposition must be one of: {', '.join(DISPOSITIONS)}.")
        reason = _clean(reason, 1000)
        if not reason:
            raise Invalid("Give the disposition's reason in a line.")
        rechecks = self._rechecks(rechecks, finding["statements"])
        counter = self._counter_search(counter_search)
        constraints_checked = _clean(constraints_checked, 1000)
        if not constraints_checked:
            raise Invalid("Say which project constraints and earlier findings the finding was checked against.")
        cost = _cost(cost)
        conn = self._conn()
        if disposition == "accept":
            # The project note is written by Dieter, only now, and the review is refused if it can't be written.
            note = self._note_text(request, finding, role, reason, rechecks)
            try:
                self.db.add_note(request["project_id"], note)
            except Exception as exc:
                raise Invalid("The review wasn't saved because the project note couldn't be written (" +
                              type(exc).__name__ + "). Try again.") from None
            conn.execute("UPDATE info_responses SET note_recorded=1 WHERE id=?", (finding["id"],))
        conn.execute(
            "INSERT INTO info_reviews (request_id,response_id,reviewer_role,reviewer_id,disposition,reason,rechecks,"
            "counter_search,constraints_checked,cost,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (request["id"], finding["id"], role, worker_id, disposition, reason, json.dumps(rechecks),
             json.dumps(counter), constraints_checked, json.dumps(cost), self.requests.clock()))
        if disposition == "accept":
            self.requests._move(request, "accepted", "accepted", role, worker_id, reason, closed_at=self.requests.clock(),
                                close_reason="finding accepted")
        elif disposition == "reject":
            self.requests._move(request, "rejected", "rejected", role, worker_id, reason,
                                closed_at=self.requests.clock(), close_reason="finding rejected")
        else:
            revisions = int(request.get("revisions") or 0) + 1
            if revisions >= MAX_REVISIONS:
                self.requests._move(request, "parked", "parked", role, worker_id,
                                    f"second revise: parked for him ({reason})", revisions=revisions,
                                    closed_at=self.requests.clock(), close_reason="revised twice")
            else:
                self.requests._move(request, "available", "revise", role, worker_id, reason, revisions=revisions)
        self.db._commit()
        return self.read(request["id"])

    @staticmethod
    def _rechecks(rechecks, claims):
        if not isinstance(rechecks, list):
            raise Invalid("Rechecks are [{claim, holds, note}]: claim is the claim's number, from 1.")
        seen, out = set(), []
        for item in rechecks[:30]:
            if not isinstance(item, dict):
                raise Invalid("Each recheck is {claim, holds, note}.")
            try:
                number = int(item.get("claim"))
            except (TypeError, ValueError):
                raise Invalid("Each recheck names the claim's number, from 1.") from None
            if not 1 <= number <= len(claims):
                raise Invalid(f"Claim {number} isn't in the finding (it has {len(claims)}).")
            holds = str(item.get("holds") or "").strip().lower()
            if holds not in HOLDS:
                raise Invalid(f"Each recheck says whether the source holds: {', '.join(HOLDS)}.")
            note = _clean(item.get("note"), 500)
            if not note:
                raise Invalid("Each recheck says what the source showed.")
            if number in seen:
                continue
            seen.add(number)
            out.append({"claim": number, "holds": holds, "note": note})
        needed = min(MIN_RECHECKS, len(claims))
        if len(out) < needed:
            raise Invalid(f"Re-check at least {needed} different claims at their source (got {len(out)}).")
        return out

    @staticmethod
    def _counter_search(counter):
        if not isinstance(counter, dict):
            raise Invalid("Run one counter-search: {query, result}.")
        query, result = _clean(counter.get("query"), 300), _clean(counter.get("result"), 1000)
        if not (query and result):
            raise Invalid("The counter-search needs the query used and what it found.")
        return {"query": query, "result": result}

    @staticmethod
    def _note_text(request, finding, reviewer_role, reason, rechecks):
        lines = [f"Research task #{request['id']} accepted after review by {reviewer_role}.",
                 f"Question: {request['question'][:500]}", f"Finding ({finding['responder_role']}): "
                 f"{finding['answer'][:1500]}"]
        for item in finding["statements"][:10]:
            lines.append(f"- [{item['label']}, {item['confidence']}] {item['text'][:300]} "
                         f"(source: {item['source'][:200]}, read {item['read_on']})")
        if finding.get("limitations"):
            lines.append("Uncertain: " + finding["limitations"][:500])
        held = sum(1 for r in rechecks if r["holds"] == "yes")
        lines.append(f"Review: {reason[:300]} ({held} of {len(rechecks)} rechecked claims held at source).")
        return "\n".join(lines)

    def queue(self, project_id=None, status="", limit=50):
        """Research tasks (newest first), counts by status, spend against the caps, and blockers (parked tasks)."""
        where, values = "user_id=? AND task_kind='research'", [self.requests._user()]
        if project_id is not None:
            where += " AND project_id=?"
            values.append(int(project_id))
        conn = self._conn()
        for row in list(conn.execute(f"SELECT id FROM info_requests WHERE {where} AND status='claimed'", values)):
            self.requests.get(row["id"])  # applies lapsed leases before counting
        counts = {row["status"]: row["n"] for row in conn.execute(
            f"SELECT status, COUNT(*) AS n FROM info_requests WHERE {where} GROUP BY status", values)}
        rows_where, rows_values = where, list(values)
        if status:
            rows_where += " AND status=?"
            rows_values.append(str(status))
        tasks = [self.requests._shape(row) for row in conn.execute(
            f"SELECT * FROM info_requests WHERE {rows_where} ORDER BY id DESC LIMIT ?",
            rows_values + [max(1, min(int(limit or 50), 200))])]
        blockers = [{"id": row["id"], "project_id": row["project_id"], "reason": row["close_reason"]}
                    for row in conn.execute(f"SELECT id, project_id, close_reason FROM info_requests WHERE {where} "
                                            "AND status='parked' ORDER BY id DESC LIMIT 20", values)]
        budget = {"lane": {"spent": self.spent(), "cap": self.lane_cap}, "task_cap": self.task_cap}
        if project_id is not None:
            budget["project"] = {"spent": self.spent(project_id), "cap": self.project_cap}
        return {"counts": counts, "tasks": tasks, "blockers": blockers, "budget": budget}

    # Reading --------------------------------------------------------------------------------------------------------

    def read(self, request_id):
        """The task, its findings, its reviews and the total recorded cost."""
        request = self._task(request_id)
        conn = self._conn()
        findings = []
        for row in conn.execute("SELECT * FROM info_responses WHERE request_id=? ORDER BY id", (request["id"],)):
            item = dict(row)
            for key in ("sources", "statements"):
                item[key] = json.loads(item.get(key) or "[]")
            item["cost"] = json.loads(item.get("cost") or "{}")
            findings.append(item)
        reviews = []
        for row in conn.execute("SELECT * FROM info_reviews WHERE request_id=? ORDER BY id", (request["id"],)):
            item = dict(row)
            for key in ("rechecks", "counter_search", "cost"):
                item[key] = json.loads(item.get(key) or ("[]" if key == "rechecks" else "{}"))
            reviews.append(item)
        total = {"tool_calls": 0, "minutes": 0.0, "credit_usd": 0.0}
        for item in [f["cost"] for f in findings] + [r["cost"] for r in reviews]:
            for name in total:
                total[name] += item.get(name) or 0
        total["minutes"] = round(total["minutes"], 2)
        total["credit_usd"] = round(total["credit_usd"], 2)
        return {"task": request, "findings": findings, "reviews": reviews, "cost": total}
