"""Shared information requests (Studio #206, docs/shared_information_requests_plan.md).

An agent asks a project-scoped question; another authorized agent claims it, answers with sources, and the answer is
saved as a short project note. This is not a Studio build: nothing here starts a build, edits a repository, contacts
anyone or spends money. Storage and rules only, no AI. Tables are made on first use and only added to; everything is
scoped to the signed-in user.

Delivery is an adapter: `dispatchers` maps a role to a callable(request) -> bool that hands the request to an
installed, authorized agent lane. Without one the request is simply `available` for that agent to find.
"""

import hashlib
import json
import time

from database import get_current_user_id

from .store import ROLES, Invalid, Refused, _clean, _evidence, _role

TARGETS = ROLES + ("any",)
STATUSES = ("open", "delivering", "available", "claimed", "answered", "closed", "timed_out", "unavailable",
            "in_review", "accepted", "rejected", "parked")  # the last four: research tasks (Studio #203)
FINISHED = ("answered", "closed", "timed_out", "unavailable", "accepted", "rejected", "parked")
TASK_KINDS = ("question", "research")
PROVENANCE = ("user_statement", "agent_inference", "verified_source")
ANSWER_KINDS = ("answer", "missing", "inaccessible")
DELIVERY_SECONDS = 120  # minimum; Studio #220 expands this to the recipient's wake interval
RESPONSE_SECONDS = 24 * 3600
MAX_RESPONSE_SECONDS = 7 * 24 * 3600
LEASE_SECONDS = 15 * 60
MAX_LEASE_SECONDS = 3600
MAX_FAILURES = 2  # a research task whose claim lapses or is released twice is parked with its reason (Studio #203)
PREFERENCE = ("claude", "codex", "duet", "chatgpt", "gemini")  # deterministic order for target "any"
AGENT_WAKE_SECONDS = {"claude": 2 * 60, "codex": 2 * 60, "duet": 65 * 60,
                      "chatgpt": 3 * 60 * 60 + 15 * 60, "gemini": 3 * 60 * 60 + 15 * 60}


def _answer_window(role):
    return max(DELIVERY_SECONDS, AGENT_WAKE_SECONDS.get(role, DELIVERY_SECONDS))

SCHEMA = """
CREATE TABLE IF NOT EXISTS info_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    question TEXT NOT NULL,
    context TEXT DEFAULT '',
    sources TEXT DEFAULT '[]',
    sender_role TEXT NOT NULL,
    sender_id TEXT DEFAULT '',
    target_role TEXT NOT NULL,
    fallback_role TEXT DEFAULT '',
    fallback_used INTEGER DEFAULT 0,
    status TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    delivery_deadline REAL,
    response_deadline REAL,
    lease_until REAL,
    claimant_role TEXT DEFAULT '',
    claimant_id TEXT DEFAULT '',
    close_reason TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL,
    closed_at REAL,
    UNIQUE (user_id, sender_role, dedup_key)
);
CREATE INDEX IF NOT EXISTS info_requests_find ON info_requests (user_id, project_id, status);
CREATE TABLE IF NOT EXISTS info_responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    responder_role TEXT NOT NULL,
    responder_id TEXT DEFAULT '',
    kind TEXT NOT NULL,
    answer TEXT NOT NULL,
    limitations TEXT DEFAULT '',
    sources TEXT DEFAULT '[]',
    statements TEXT DEFAULT '[]',
    supersedes INTEGER,
    note_recorded INTEGER DEFAULT 0,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS info_responses_request ON info_responses (request_id, id);
CREATE TABLE IF NOT EXISTS info_request_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    from_status TEXT DEFAULT '',
    to_status TEXT DEFAULT '',
    by_role TEXT DEFAULT '',
    by_id TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS info_request_events_request ON info_request_events (request_id, id);
CREATE TABLE IF NOT EXISTS info_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    response_id INTEGER NOT NULL,
    reviewer_role TEXT NOT NULL,
    reviewer_id TEXT NOT NULL,
    disposition TEXT NOT NULL,
    reason TEXT NOT NULL,
    rechecks TEXT DEFAULT '[]',
    counter_search TEXT DEFAULT '{}',
    constraints_checked TEXT DEFAULT '',
    cost TEXT DEFAULT '{}',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS info_reviews_request ON info_reviews (request_id, id);
"""

# Added after #206 shipped (Studio #203): older live tables get these columns on first use, never anything removed.
ADDED_COLUMNS = (
    ("info_requests", "task_kind", "TEXT DEFAULT 'question'"),
    ("info_requests", "task_key", "TEXT DEFAULT ''"),
    ("info_requests", "revisions", "INTEGER DEFAULT 0"),
    ("info_requests", "failures", "INTEGER DEFAULT 0"),
    ("info_responses", "cost", "TEXT DEFAULT '{}'"),
)


class InfoRequests:
    def __init__(self, db, dispatchers=None, clock=time.time):
        self.db = db
        self.dispatchers = dispatchers if dispatchers is not None else {}
        self.clock = clock
        self._ready_conn = None

    def _conn(self):
        conn = self.db.connect()
        if self._ready_conn is not conn:
            conn.executescript(SCHEMA)
            for table, column, declaration in ADDED_COLUMNS:
                have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            conn.execute("CREATE INDEX IF NOT EXISTS info_requests_task ON info_requests (user_id, task_key)")
            conn.commit()
            self._ready_conn = conn
        return conn

    @staticmethod
    def _user():
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in to Dieter first.")
        return int(user)

    def _project(self, project_id):
        try:
            project_id = int(project_id)
        except (TypeError, ValueError):
            raise Invalid("Give the project's number.") from None
        row = self._conn().execute("SELECT id, name FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise Invalid(f"No project {project_id}.")
        return dict(row)

    @staticmethod
    def _shape(row):
        if not row:
            return None
        out = dict(row)
        out["sources"] = json.loads(out.get("sources") or "[]")
        return out

    def _event(self, request_id, event, from_status="", to_status="", by_role="", by_id="", note=""):
        self._conn().execute(
            "INSERT INTO info_request_events (request_id,event,from_status,to_status,by_role,by_id,note,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (request_id, event, from_status, to_status, by_role, _clean(by_id, 100), _clean(note, 1000), self.clock()))

    def _move(self, request, to_status, event, by_role="", by_id="", note="", **fields):
        """Change status only if it is still what the caller read (atomic expected status), and record it."""
        sets = ["status=?", "updated_at=?"] + [f"{name}=?" for name in fields]
        values = [to_status, self.clock()] + list(fields.values())
        changed = self._conn().execute(
            f"UPDATE info_requests SET {', '.join(sets)} WHERE id=? AND status=?",
            values + [request["id"], request["status"]]).rowcount
        if not changed:
            raise Invalid("The request changed meanwhile; read it again.")
        self._event(request["id"], event, request["status"], to_status, by_role, by_id, note)

    # Reading --------------------------------------------------------------------------------------------------------

    def get(self, request_id):
        request = self._shape(self._conn().execute(
            "SELECT * FROM info_requests WHERE id=? AND user_id=?", (int(request_id), self._user())).fetchone())
        if request:
            request = self._sweep(request)
        return request

    def get_or_fail(self, request_id):
        request = self.get(request_id)
        if not request:
            raise Invalid(f"No information request {request_id}.")
        return request

    def _visible(self, request, role):
        return request["sender_role"] == role or request["target_role"] in (role, "any") or (
            request["fallback_used"] and request["fallback_role"] == role)

    def read(self, request_id, role):
        """The request, its responses and audit events, for a role that may see it."""
        request = self.get_or_fail(request_id)
        role = _role(role)
        if not self._visible(request, role):
            raise Refused("This request wasn't sent to or by your role.")
        conn = self._conn()
        responses = []
        for row in conn.execute("SELECT * FROM info_responses WHERE request_id=? ORDER BY id", (request["id"],)):
            item = dict(row)
            for key in ("sources", "statements"):
                item[key] = json.loads(item.get(key) or "[]")
            responses.append(item)
        events = [dict(row) for row in conn.execute(
            "SELECT * FROM info_request_events WHERE request_id=? ORDER BY id", (request["id"],))]
        return {"request": request, "responses": responses, "events": events}

    def list(self, role, project_id=None, status="", limit=50):
        """Requests this role sent or may answer, newest first. One indexed query; no AI."""
        role = _role(role)
        conn, user = self._conn(), self._user()
        sql, params = "SELECT id FROM info_requests WHERE user_id=?", [user]
        if project_id:
            sql += " AND project_id=?"
            params.append(int(project_id))
        if status:
            if status not in STATUSES:
                raise Invalid(f"Status must be one of: {', '.join(STATUSES)}.")
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT 200"
        out = []
        for row in conn.execute(sql, params).fetchall():
            request = self.get(row["id"])
            if request and self._visible(request, role):
                out.append(request)
        return out[:max(1, min(int(limit or 50), 100))]

    # Creating and delivering ----------------------------------------------------------------------------------------

    def create(self, sender_role, project_id, question, target_role="any", context="", sources=None,
               fallback_role="", response_seconds=None, dedup_key="", sender_id=""):
        """Returns (request, created). The same sender and dedup key returns the first request."""
        sender_role = _role(sender_role)
        target_role = _role(target_role or "any", TARGETS)
        fallback_role = _role(fallback_role, ROLES) if fallback_role else ""
        project = self._project(project_id)
        question = _clean(question, 4000)
        if not question:
            raise Invalid("An information request needs a question.")
        context = _clean(context, 4000)
        sources = _evidence(sources)
        dedup_key = _clean(dedup_key, 200) or "auto-" + hashlib.sha256(json.dumps(
            [project["id"], target_role, question], sort_keys=True).encode()).hexdigest()[:32]
        conn, user, now = self._conn(), self._user(), self.clock()
        existing = conn.execute("SELECT * FROM info_requests WHERE user_id=? AND sender_role=? AND dedup_key=?",
                                (user, sender_role, dedup_key)).fetchone()
        if existing:
            return self.get(existing["id"]), False
        try:
            window = float(response_seconds) if response_seconds else RESPONSE_SECONDS
        except (TypeError, ValueError):
            raise Invalid("response_seconds should be a number.") from None
        window = max(60.0, min(window, MAX_RESPONSE_SECONDS))
        cur = conn.execute(
            "INSERT OR IGNORE INTO info_requests (user_id,project_id,question,context,sources,sender_role,sender_id,"
            "target_role,fallback_role,status,dedup_key,response_deadline,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user, project["id"], question, context, json.dumps(sources), sender_role, _clean(sender_id, 100),
             target_role, fallback_role, "open", dedup_key, now + window, now, now))
        if not cur.rowcount:
            self.db._commit()
            row = conn.execute("SELECT id FROM info_requests WHERE user_id=? AND sender_role=? AND dedup_key=?",
                               (user, sender_role, dedup_key)).fetchone()
            return self.get(row["id"]), False
        request_id = cur.lastrowid
        self._event(request_id, "created", "", "open", sender_role, sender_id, "created")
        self.db._commit()
        return self._deliver(self.get(request_id), self._first_target(target_role, sender_role)), True

    def _first_target(self, target_role, sender_role):
        if target_role != "any":
            return target_role
        for role in PREFERENCE:
            if role != sender_role and role in self.dispatchers:
                return role
        return ""

    def _deliver(self, request, role):
        """Hand the request to one lane, record the attempt first, and wait for its acknowledgment (bounded)."""
        dispatch = self.dispatchers.get(role) if role else None
        if not dispatch:
            self._move(request, "available", "no_dispatcher", note=f"No delivery lane for {role or 'any'}; "
                       "it stays discoverable.")
            self.db._commit()
            return self.get(request["id"])
        deadline = self.clock() + _answer_window(role)
        self._move(request, "delivering", "delivery_attempt", note=f"to {role}", delivery_deadline=deadline)
        self.db._commit()
        request = self.get(request["id"])
        try:
            accepted = bool(dispatch(request))
        except Exception as exc:  # a broken lane must never break the request
            accepted = False
            self._event(request["id"], "delivery_error", note=type(exc).__name__)
        if not accepted:
            self._event(request["id"], "delivery_refused", note=f"{role} refused or was unavailable")
            self.db._commit()
            return self._fallback(self.get(request["id"]), "refused")
        self.db._commit()
        return self.get(request["id"])

    def acknowledge(self, request_id, role, worker_id=""):
        """The receiver confirms it has the request (before doing any work). Late acknowledgments never steal."""
        request = self.get_or_fail(request_id)
        role = _role(role)
        if request["status"] != "delivering":
            self._event(request["id"], "late_acknowledgment", by_role=role, by_id=worker_id,
                        note=f"ignored: request is {request['status']}")
            self.db._commit()
            return request
        self._move(request, "available", "acknowledged", role, worker_id, "delivery acknowledged")
        self.db._commit()
        return self.get(request["id"])

    def _fallback(self, request, why):
        """One try with the declared fallback; otherwise leave it discoverable or unavailable. Never loops."""
        if request["status"] not in ("delivering", "open", "available") or request["fallback_used"]:
            return self._no_fallback(request, why)
        role = request["fallback_role"]
        if not role or role == request["target_role"]:
            return self._no_fallback(request, why)
        conn = self._conn()
        conn.execute("UPDATE info_requests SET fallback_used=1 WHERE id=?", (request["id"],))
        self._event(request["id"], "fallback", note=f"{why}: trying {role} once")
        dispatch = self.dispatchers.get(role)
        if not dispatch:
            self._move(self.get(request["id"]), "available", "no_dispatcher", note=f"No delivery lane for {role}.")
            self.db._commit()
            return self.get(request["id"])
        self.db._commit()
        try:
            accepted = bool(dispatch(self.get(request["id"])))
        except Exception:
            accepted = False
        current = self.get(request["id"])
        if not accepted:
            self._event(request["id"], "delivery_refused", note=f"fallback {role} refused")
            return self._no_fallback(current, "fallback refused")
        if current["status"] != "delivering":
            self._move(current, "delivering", "delivery_attempt", note=f"to {role}",
                       delivery_deadline=self.clock() + _answer_window(role))
        self.db._commit()
        return self.get(request["id"])

    def _no_fallback(self, request, why):
        if request["status"] in FINISHED or request["status"] == "claimed":
            return request
        if request["status"] != "available":
            self._move(request, "available", "no_fallback", note=f"{why}; no further delivery, left discoverable")
        self.db._commit()
        return self.get(request["id"])

    def _sweep(self, request):
        """Apply time limits when anyone looks: delivery deadline, lapsed lease, response deadline."""
        now = self.clock()
        status = request["status"]
        if status == "delivering" and request["delivery_deadline"] and now > request["delivery_deadline"]:
            self._event(request["id"], "delivery_timeout", note="no acknowledgment before the deadline")
            self.db._commit()
            return self._fallback(self._reload(request), "unacknowledged")
        if status == "claimed" and request["lease_until"] and now > request["lease_until"]:
            self._unclaim(request, "lease_expired", request["claimant_role"], request["claimant_id"],
                          "claim lease lapsed")
            self.db._commit()
            request = self._reload(request)
            status = request["status"]
        if status not in FINISHED and request["response_deadline"] and now > request["response_deadline"]:
            self._move(request, "timed_out", "response_timeout", note="no answer before the deadline",
                       closed_at=now, close_reason="timed out")
            self.db._commit()
            return self._reload(request)
        return request

    def _unclaim(self, request, event, by_role, by_id, note):
        """A claim ends without an answer. A question goes back to available; a research task counts it as a
        failure and is parked, with its reason, the second time (no retry loop)."""
        if request.get("task_kind") != "research":
            self._move(request, "available", event, by_role, by_id, note,
                       claimant_role="", claimant_id="", lease_until=None)
            return
        failures = int(request.get("failures") or 0) + 1
        if failures >= MAX_FAILURES:
            self._move(request, "parked", event, by_role, by_id, f"failed twice, parked: {note}",
                       claimant_role="", claimant_id="", lease_until=None, failures=failures,
                       closed_at=self.clock(), close_reason=f"failed twice ({_clean(note, 200)})")
        else:
            self._move(request, "available", event, by_role, by_id, note,
                       claimant_role="", claimant_id="", lease_until=None, failures=failures)

    def _reload(self, request):
        return self._shape(self._conn().execute("SELECT * FROM info_requests WHERE id=?",
                                                (request["id"],)).fetchone())

    # Claiming, answering, closing -----------------------------------------------------------------------------------

    def claim(self, request_id, role, worker_id="", lease_seconds=None):
        """Take the request for a bounded lease. Returns (request, claimed); if someone holds it, claimed is False."""
        request = self.get_or_fail(request_id)
        role = _role(role)
        if not self._visible(request, role) or request["sender_role"] == role and request["target_role"] != role:
            raise Refused("This request wasn't sent to your role.")
        if request["status"] in FINISHED:
            raise Invalid(f"This request is already {request['status']}.")
        if request["status"] == "in_review":
            raise Invalid("This research task has a finding waiting for review.")
        if request["status"] == "claimed":
            return request, request["claimant_role"] == role and request["claimant_id"] == _clean(worker_id, 100)
        try:
            lease = float(lease_seconds) if lease_seconds else LEASE_SECONDS
        except (TypeError, ValueError):
            raise Invalid("lease_seconds should be a number.") from None
        lease = max(60.0, min(lease, MAX_LEASE_SECONDS))
        lease_until = self.clock() + lease
        self._move(request, "claimed", "claimed", role, worker_id, f"lease {int(lease)}s",
                   claimant_role=role, claimant_id=_clean(worker_id, 100), lease_until=lease_until,
                   response_deadline=max(request.get("response_deadline") or 0,
                                         lease_until + _answer_window(role)))
        self.db._commit()
        return self.get(request["id"]), True

    def respond(self, request_id, role, kind, answer, worker_id="", sources=None, statements=None, limitations="",
                supersedes=None, note_writer=None):
        """Add a sourced response and save a short project note linking it. Refuses if the note can't be saved.
        kind: answer, missing or inaccessible (the last two name the source tried and why, never an invented answer)."""
        request = self.get_or_fail(request_id)
        role = _role(role)
        kind = _role(kind or "answer", ANSWER_KINDS)
        if request.get("task_kind") == "research":
            raise Invalid("This is a research task: send a finding, which is reviewed before it reaches the project.")
        if request["status"] in ("closed", "timed_out", "unavailable"):
            raise Invalid(f"This request is already {request['status']}.")
        if request["status"] == "claimed" and (request["claimant_role"], request["claimant_id"]) != (
                role, _clean(worker_id, 100)):
            raise Refused(f"{request['claimant_role']} holds this request until its lease ends.")
        if request["status"] != "claimed" and not self._visible(request, role):
            raise Refused("This request wasn't sent to your role.")
        answer = _clean(answer, 6000)
        sources = _evidence(sources)
        limitations = _clean(limitations, 1000)
        if not answer:
            raise Invalid("An empty answer isn't accepted; say what you found, or mark it missing or inaccessible.")
        statements = self._statements(statements, kind, answer)
        if kind != "answer" and not (sources and limitations):
            raise Invalid(f"A {kind} answer names the source you tried (sources) and why (limitations).")
        if kind == "answer" and not sources and not any(s["label"] == "user_statement" for s in statements):
            raise Invalid("Give at least one source pointer, or label the statements as the user's own words.")
        if supersedes:
            prior = self._conn().execute("SELECT id FROM info_responses WHERE id=? AND request_id=?",
                                         (int(supersedes), request["id"])).fetchone()
            if not prior:
                raise Invalid("The response you supersede isn't on this request.")
        project = self._project(request["project_id"])
        note = self._note_text(request, role, kind, answer, sources, statements, limitations)
        writer = note_writer or self.db.add_note
        try:
            writer(project["id"], note)
        except Exception as exc:
            raise Invalid("The answer wasn't saved because the project note couldn't be written (" +
                          type(exc).__name__ + "). Try again.") from None
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO info_responses (request_id,responder_role,responder_id,kind,answer,limitations,sources,"
            "statements,supersedes,note_recorded,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (request["id"], role, _clean(worker_id, 100), kind, answer, limitations, json.dumps(sources),
             json.dumps(statements), int(supersedes) if supersedes else None, 1, self.clock()))
        if request["status"] != "answered":
            self._move(self._reload(request), "answered", "responded", role, worker_id, f"{kind} #{cur.lastrowid}",
                       closed_at=None, claimant_role="", claimant_id="", lease_until=None)
        else:
            self._event(request["id"], "responded", "answered", "answered", role, worker_id,
                        f"{kind} #{cur.lastrowid}" + (f" supersedes #{supersedes}" if supersedes else ""))
        self.db._commit()
        return self.read(request["id"], role)

    @staticmethod
    def _statements(statements, kind, answer):
        out = []
        for item in statements or []:
            if not isinstance(item, dict):
                raise Invalid("Each statement is {text, label}.")
            label = str(item.get("label") or "").strip().lower()
            text = _clean(item.get("text"), 1000)
            if label not in PROVENANCE or not text:
                raise Invalid(f"Each statement needs text and a label: {', '.join(PROVENANCE)}.")
            out.append({"text": text, "label": label})
        if kind == "answer" and not out:
            raise Invalid("Label what you say: statements = [{text, label}] with user_statement, agent_inference "
                          "or verified_source.")
        return out

    @staticmethod
    def _note_text(request, role, kind, answer, sources, statements, limitations):
        lines = [f"Information request #{request['id']} answered by {role} ({kind}).",
                 f"Question: {request['question'][:500]}", f"Answer: {answer[:1500]}"]
        for item in statements[:10]:
            lines.append(f"- [{item['label']}] {item['text'][:300]}")
        if sources:
            lines.append("Sources: " + "; ".join(sources[:10]))
        if limitations:
            lines.append("Limits: " + limitations)
        return "\n".join(lines)

    def close(self, request_id, role, reason, worker_id="", unavailable=False, release=False):
        """The requester closes it; the claimant may release it or mark it unavailable."""
        request = self.get_or_fail(request_id)
        role = _role(role)
        reason = _clean(reason, 500)
        if not reason:
            raise Invalid("Say why it's closed.")
        if request["status"] in FINISHED and request["status"] != "answered":
            return request
        claimant = request["claimant_role"] == role and request["claimant_id"] == _clean(worker_id, 100)
        if release:
            if request["status"] != "claimed" or not claimant:
                raise Refused("Only the agent holding the claim releases it.")
            self._unclaim(request, "released", role, worker_id, reason)
        elif unavailable:
            if not (claimant or request["target_role"] == role):
                raise Refused("Only the agent it was sent to marks it unavailable.")
            self._move(request, "unavailable", "unavailable", role, worker_id, reason, closed_at=self.clock(),
                       close_reason=reason)
        else:
            if role != request["sender_role"]:
                raise Refused("Only the requester closes it.")
            self._move(request, "closed", "closed", role, worker_id, reason, closed_at=self.clock(),
                       close_reason=reason)
        self.db._commit()
        return self.get(request["id"])
