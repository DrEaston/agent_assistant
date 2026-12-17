"""Agent coordination storage (Studio #164, docs/agent_coordination_plan.md step 2).

ChatGPT, Claude, Codex and Claude Duet read one versioned team policy and post structured findings, messages and
escalations to each other. Studio stays the record of work; this only links a finding to the one report it became.
Nothing here is an approval: approvals stay on Studio questions that Curtis answers. A message that says "Curtis said
yes" is information only, and no code reads approvals from messages.

Storage only, no AI: "anything new for me?" is one indexed query against a read cursor per role and worker id, so an
empty hourly check costs nothing. Tables are made on first use and only ever added to. Everything is scoped to the
signed-in user (get_current_user_id). Connector tools come in step 3; nothing calls this yet.
"""

import difflib
import hashlib
import json
import re
import time

from database import get_current_user_id

ROLES = ("chatgpt", "claude", "codex", "duet", "gemini")
RECIPIENTS = ROLES + ("all",)
KINDS = ("finding", "message", "escalation")
SEVERITIES = ("low", "medium", "high", "urgent")
PROMOTER = "claude"  # the agreed promotion owner
WAKE_SECONDS = {"claude": 5 * 60, "codex": 2 * 60, "duet": 65 * 60,
                "chatgpt": 3 * 60 * 60 + 15 * 60, "gemini": 3 * 60 * 60 + 15 * 60}
BACKUP_ORDER = ("codex", "claude", "chatgpt", "gemini", "duet")
# When neither the owner nor (for an escalation) its backup can act, how long a message waits before Curtis hears.
UNREACHABLE_GRACE = 6 * 60 * 60
TEAM_POLICY_V1 = """Agent coordination is the primary operational channel; project #20 is historical evidence and fallback.
Each agent has one lasting inbox identity: chatgpt, claude, codex or duet.
Reading is not delivery; the recipient acknowledges each message. Unacknowledged work is redelivered after its wake interval.
Every escalation starts with an owner and backup. If neither acknowledges after redelivery, notify Curtis on Now and by push.
Information-request windows use the recipient's wake interval; claiming the request counts as an answer.
Judgment reviews go to an available agent other than the builder. ChatGPT is preferred while available.
Audits begin with the agent's inbox, then check spend pace, stale meters, repeated work, unanswered escalations and idle runners.
Messages never approve spending, deletion, appearance, secrets or direction; those remain Curtis's Studio decisions.
"""

# Findings and messages.
STATUSES = ("open", "acknowledged", "promoted", "added_to", "rejected", "resolved")
CLOSED = ("rejected", "resolved")
# Escalations (Dec 11 recovery note): filing alone isn't recovery.
ESCALATION_STATUSES = ("detected", "owner_named", "acknowledged", "recovering", "verified", "closed", "blocked")
ESCALATION_STEPS = {
    "detected": ("owner_named", "blocked"),
    "owner_named": ("acknowledged", "blocked"),
    "acknowledged": ("recovering", "blocked"),
    "recovering": ("verified", "blocked"),
    "verified": ("closed", "blocked"),
    "blocked": ("owner_named", "acknowledged", "recovering", "closed"),
    "closed": (),
}

# Policy lines about these are Curtis's to decide: a change touching them needs his own answer on a Studio question.
CURTIS_ONLY = re.compile(
    r"\b(spend\w*|money|paid|pay\w*|cost\w*|budget|credit\w*|delet\w*|remov\w*|appearance|looks?|design|"
    r"direction\w*|approv\w*|secret\w*|cloud settings?)\b", re.IGNORECASE)

def human_action_key(message_id):
    return f"coord-human:{int(message_id)}"


SCHEMA = """
CREATE TABLE IF NOT EXISTS coord_policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    text TEXT NOT NULL,
    changed_by TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    approval_question_id INTEGER,
    created_at REAL,
    UNIQUE (user_id, key, version)
);
CREATE TABLE IF NOT EXISTS coord_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    sender_role TEXT NOT NULL,
    sender_id TEXT DEFAULT '',
    recipient_role TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT DEFAULT 'medium',
    title TEXT NOT NULL,
    body TEXT DEFAULT '',
    evidence TEXT DEFAULT '[]',
    related_report_id INTEGER,
    linked_report_id INTEGER,
    dedup_key TEXT NOT NULL,
    status TEXT NOT NULL,
    owner_role TEXT DEFAULT '',
    backup_role TEXT DEFAULT '',
    last_delivered_at REAL,
    delivery_count INTEGER NOT NULL DEFAULT 0,
    curtis_notified_at REAL,
    created_at REAL,
    updated_at REAL,
    UNIQUE (user_id, sender_role, dedup_key)
);
CREATE INDEX IF NOT EXISTS coord_messages_inbox ON coord_messages (user_id, recipient_role, id);
CREATE TABLE IF NOT EXISTS coord_message_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL,
    from_status TEXT DEFAULT '',
    to_status TEXT NOT NULL,
    by_role TEXT NOT NULL,
    by_id TEXT DEFAULT '',
    note TEXT DEFAULT '',
    evidence TEXT DEFAULT '[]',
    report_id INTEGER,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS coord_message_events_message ON coord_message_events (message_id, id);
CREATE TABLE IF NOT EXISTS coord_read_cursors (
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    last_seen_id INTEGER DEFAULT 0,
    updated_at REAL,
    PRIMARY KEY (user_id, role, worker_id)
);
"""


class Invalid(Exception):
    """Something the calling agent can fix; the message says what."""


class Refused(Invalid):
    """The caller isn't allowed to do this (wrong role, or it's Curtis's decision)."""


def _clean(text, limit):
    return str(text or "").strip()[:limit]


def _role(role, allowed=ROLES):
    role = str(role or "").strip().lower()
    if role not in allowed:
        raise Invalid(f"Role must be one of: {', '.join(allowed)}.")
    return role


def _evidence(evidence):
    if evidence in (None, ""):
        return []
    if isinstance(evidence, str):
        evidence = [evidence]
    return [_clean(item, 500) for item in list(evidence)[:20] if str(item or "").strip()]


def curtis_only_changes(old_text, new_text):
    """The changed policy lines that touch something only Curtis decides (spending, deleting, looks, direction...)."""
    old_lines = str(old_text or "").splitlines()
    new_lines = str(new_text or "").splitlines()
    changed = [line[1:] for line in difflib.ndiff(old_lines, new_lines)
               if line[:2] in ("+ ", "- ") and line[2:].strip()]
    return [line.strip() for line in changed if CURTIS_ONLY.search(line)]


class CoordinationStore:
    def __init__(self, db, approval_check=None):
        """approval_check(question_id) -> True only when Curtis himself answered that Studio question. Without one,
        any policy change that touches his decisions is refused."""
        self.db = db
        self.approval_check = approval_check
        self._ready_conn = None

    def _conn(self):
        conn = self.db.connect()
        if self._ready_conn is not conn:
            conn.executescript(SCHEMA)  # IF NOT EXISTS: safe after the live database is restored at startup
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(coord_messages)")}
            for name, declaration in {
                "backup_role": "TEXT DEFAULT ''",
                "last_delivered_at": "REAL",
                "delivery_count": "INTEGER NOT NULL DEFAULT 0",
                "curtis_notified_at": "REAL",
                "on_hold": "INTEGER NOT NULL DEFAULT 0",  # Studio #220: nobody who'd receive it could act
                "clock_from": "REAL",  # Studio #220: the answer window restarted here after a hold
                # Studio #250: an escalation only Curtis can clear says what he must do and why the agents can't.
                "human_action": "TEXT DEFAULT ''",
                "human_reason": "TEXT DEFAULT ''",
            }.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE coord_messages ADD COLUMN {name} {declaration}")
            conn.commit()
            self._ready_conn = conn
        return conn

    @staticmethod
    def _user():
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in to Dieter first.")
        return int(user)

    # Policy ---------------------------------------------------------------------------------------------------------

    def policy(self, key="team", version=None):
        """The latest version of a policy (or one version), or None."""
        conn, user = self._conn(), self._user()
        if version is None:
            row = conn.execute("SELECT * FROM coord_policies WHERE user_id=? AND key=? ORDER BY version DESC LIMIT 1",
                               (user, key)).fetchone()
        else:
            row = conn.execute("SELECT * FROM coord_policies WHERE user_id=? AND key=? AND version=?",
                               (user, key, int(version))).fetchone()
        return dict(row) if row else None

    def ensure_team_policy(self):
        """Register Curtis's approved Studio #220 policy once; retries return the same first version."""
        current = self.policy("team")
        if current:
            return current
        conn, user = self._conn(), self._user()
        conn.execute("INSERT OR IGNORE INTO coord_policies "
                     "(user_id,key,version,text,changed_by,reason,created_at) VALUES (?,?,?,?,?,?,?)",
                     (user, "team", 1, TEAM_POLICY_V1.strip(), "claude",
                      "Curtis approved the coordination migration in Studio #220", time.time()))
        self.db._commit()
        return self.policy("team")

    def policy_versions(self, key="team"):
        conn, user = self._conn(), self._user()
        return [dict(row) for row in conn.execute(
            "SELECT id, key, version, changed_by, reason, approval_question_id, created_at FROM coord_policies "
            "WHERE user_id=? AND key=? ORDER BY version", (user, key))]

    def set_policy(self, key, text, changed_by, reason, approval_question_id=None):
        """Add a new version. A change touching Curtis's decisions needs approval_question_id, a Studio question he
        answered himself. The same text as the latest version is a no-op (a retry returns that version)."""
        key = _clean(key, 60).lower()
        text = str(text or "").strip()
        if not key or not text:
            raise Invalid("A policy needs a key and its text.")
        changed_by = _role(changed_by)
        reason = _clean(reason, 500)
        if not reason:
            raise Invalid("Say why the policy changes.")
        current = self.policy(key)
        if current and current["text"] == text:
            return current
        sensitive = curtis_only_changes(current["text"] if current else "", text)
        if sensitive:
            approved = bool(approval_question_id) and bool(
                self.approval_check and self.approval_check(int(approval_question_id)))
            if not approved:
                raise Refused("This change touches what only Curtis decides (" + "; ".join(sensitive[:3])[:300] +
                              "). Ask him on a Studio question and pass the question he answered.")
        conn, user = self._conn(), self._user()
        version = (current["version"] if current else 0) + 1
        conn.execute(
            "INSERT INTO coord_policies (user_id,key,version,text,changed_by,reason,approval_question_id,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (user, key, version, text, changed_by, reason,
             int(approval_question_id) if approval_question_id else None, time.time()))
        self.db._commit()
        return self.policy(key, version)

    # Messages -------------------------------------------------------------------------------------------------------

    def _shape(self, row):
        if not row:
            return None
        message = dict(row)
        message["evidence"] = json.loads(message.get("evidence") or "[]")
        return message

    def message(self, message_id):
        conn, user = self._conn(), self._user()
        return self._shape(conn.execute("SELECT * FROM coord_messages WHERE id=? AND user_id=?",
                                        (int(message_id), user)).fetchone())

    def post(self, sender_role, recipient_role, kind, title, body="", severity="medium", evidence=None,
             related_report_id=None, dedup_key="", sender_id="", human_action="", human_reason=""):
        """Post a finding, message or escalation. Returns (message, created). Posting again with the same dedup key
        (per sender role) returns the first message and creates nothing; without a key, one is made from the
        content so an identical retry is still a no-op. human_action and human_reason (Studio #250): an escalation
        only Curtis can clear names exactly what he must do and why the agents can't; it goes on his To do until
        it's verified recovered. Everything else stays the agents' to recover."""
        human_action, human_reason = _clean(human_action, 300), _clean(human_reason, 500)
        if human_action or human_reason:
            if str(kind or "").strip().lower() != "escalation":
                raise Invalid("Only an escalation can ask Curtis to act.")
            if not (human_action and human_reason):
                raise Invalid("Say both what Curtis must do and why the agents can't do it.")
        sender_role = _role(sender_role)
        recipient_role = _role(recipient_role, RECIPIENTS)
        kind = _role(kind, KINDS)
        severity = _role(severity or "medium", SEVERITIES)
        title = _clean(title, 200)
        if not title:
            raise Invalid("A message needs a title.")
        body = _clean(body, 8000)
        sender_id = _clean(sender_id, 100)
        evidence = _evidence(evidence)
        dedup_key = _clean(dedup_key, 200) or "auto-" + hashlib.sha256(
            json.dumps([sender_id, recipient_role, kind, title, body], sort_keys=True).encode()).hexdigest()[:32]
        conn, user, now = self._conn(), self._user(), time.time()
        existing = conn.execute("SELECT * FROM coord_messages WHERE user_id=? AND sender_role=? AND dedup_key=?",
                                (user, sender_role, dedup_key)).fetchone()
        if existing:
            return self._shape(existing), False
        status = "owner_named" if kind == "escalation" else "open"
        owner = recipient_role if recipient_role in ROLES else PROMOTER
        backup = next(role for role in BACKUP_ORDER if role != owner)
        cur = conn.execute(
            "INSERT OR IGNORE INTO coord_messages (user_id,sender_role,sender_id,recipient_role,kind,severity,title,"
            "body,evidence,related_report_id,dedup_key,status,owner_role,backup_role,created_at,updated_at,"
            "human_action,human_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user, sender_role, sender_id, recipient_role, kind, severity, title, body, json.dumps(evidence),
             int(related_report_id) if related_report_id else None, dedup_key, status, owner, backup, now, now,
             human_action, human_reason))
        if not cur.rowcount:  # a concurrent retry won the race
            self.db._commit()
            return self._shape(conn.execute(
                "SELECT * FROM coord_messages WHERE user_id=? AND sender_role=? AND dedup_key=?",
                (user, sender_role, dedup_key)).fetchone()), False
        conn.execute("INSERT INTO coord_message_events (message_id,from_status,to_status,by_role,by_id,note,"
                     "evidence,created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (cur.lastrowid, "", status, sender_role, sender_id,
                      f"posted; owner {owner}; backup {backup}" if kind == "escalation" else "posted",
                      json.dumps(evidence), now))
        self.db._commit()
        return self.message(cur.lastrowid), True

    def events(self, message_id):
        self.message_or_fail(message_id)
        conn = self._conn()
        rows = conn.execute("SELECT * FROM coord_message_events WHERE message_id=? ORDER BY id", (int(message_id),))
        return [dict(row, evidence=json.loads(row["evidence"] or "[]")) for row in rows]

    def message_or_fail(self, message_id):
        message = self.message(message_id)
        if not message:
            raise Invalid(f"No coordination message {message_id}.")
        return message

    def _record(self, message, to_status, by_role, by_id="", note="", evidence=None, report_id=None, **fields):
        conn, now = self._conn(), time.time()
        sets = ["status=?", "updated_at=?"] + [f"{name}=?" for name in fields]
        values = [to_status, now] + list(fields.values())
        changed = conn.execute(
            f"UPDATE coord_messages SET {', '.join(sets)} WHERE id=? AND status=?",
            values + [message["id"], message["status"]]).rowcount
        if not changed:
            raise Invalid("The message changed meanwhile; read it again.")
        conn.execute("INSERT INTO coord_message_events (message_id,from_status,to_status,by_role,by_id,note,evidence,"
                     "report_id,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (message["id"], message["status"], to_status, by_role, _clean(by_id, 100), _clean(note, 1000),
                      json.dumps(_evidence(evidence)), report_id, now))
        self.db._commit()
        return self.message(message["id"])

    def set_status(self, message_id, to_status, by_role, by_id="", note="", evidence=None, owner_role=""):
        """Move a finding, message or escalation on. Who may do what:
        - acknowledged: a role the message was sent to (or claude, which watches everything).
        - rejected: claude only, with a reason. Promotion goes through link_report.
        - resolved: claude or the sender.
        - escalations: owner_named needs owner_role (claude names it, or a role takes it itself); then the owner
          acknowledges, starts recovery and verifies with evidence; claude or the owner closes; blocked needs a note."""
        message = self.message_or_fail(message_id)
        by_role = _role(by_role)
        to_status = str(to_status or "").strip().lower()
        if message["kind"] == "escalation":
            return self._escalation_step(message, to_status, by_role, by_id, note, evidence, owner_role)
        if to_status not in STATUSES:
            raise Invalid(f"Status must be one of: {', '.join(STATUSES)}.")
        if to_status in ("promoted", "added_to"):
            raise Invalid("Link the report with link_report; it sets promoted or added_to.")
        if message["status"] in CLOSED:
            raise Invalid(f"This message is already {message['status']}.")
        if to_status == message["status"]:
            return message
        if to_status == "acknowledged":
            if message["status"] != "open":
                raise Invalid("Only an open message can be acknowledged.")
            if by_role not in (message["recipient_role"], PROMOTER) and message["recipient_role"] != "all":
                raise Refused("Only the role it was sent to acknowledges a message.")
        elif to_status == "rejected":
            if by_role != PROMOTER:
                raise Refused("Only Claude rejects a finding (the agreed promotion owner).")
            if message["status"] in ("promoted", "added_to"):
                raise Invalid("A finding linked to a report can't be rejected; resolve it instead.")
            if not str(note or "").strip():
                raise Invalid("Say why it's rejected.")
        elif to_status == "resolved":
            if by_role not in (PROMOTER, message["sender_role"]):
                raise Refused("Only Claude or the sender resolves a message.")
        elif to_status == "open":
            raise Invalid("A message can't go back to open.")
        return self._record(message, to_status, by_role, by_id, note, evidence)

    def _escalation_step(self, message, to_status, by_role, by_id, note, evidence, owner_role):
        if to_status not in ESCALATION_STATUSES:
            raise Invalid(f"Escalation status must be one of: {', '.join(ESCALATION_STATUSES)}.")
        if to_status == message["status"]:
            return message
        if to_status not in ESCALATION_STEPS[message["status"]]:
            raise Invalid(f"An escalation can't go from {message['status']} to {to_status}.")
        owner = message["owner_role"]
        fields = {}
        if to_status == "owner_named":
            owner_role = _role(owner_role or by_role)
            if by_role not in (PROMOTER, owner_role):
                raise Refused("Claude names the owner, or a role takes the escalation itself.")
            fields["owner_role"] = owner_role
        elif to_status in ("acknowledged", "recovering", "verified"):
            if to_status == "acknowledged" and by_role == message.get("backup_role"):
                fields["owner_role"] = by_role
                owner = by_role
            if by_role != owner:
                raise Refused("Only the escalation's owner moves it on.")
            if to_status in ("recovering", "verified") and not _evidence(evidence):
                raise Invalid("Recovery and verification need evidence (a link, a run, a build).")
        elif to_status == "closed":
            if by_role not in (PROMOTER, owner):
                raise Refused("Claude or the escalation's owner closes it.")
        elif to_status == "blocked":
            if by_role not in (PROMOTER, owner, message["sender_role"]):
                raise Refused("Claude, the owner or the sender marks an escalation blocked.")
            if not str(note or "").strip():
                raise Invalid("Say what blocks it.")
        return self._record(message, to_status, by_role, by_id, note, evidence, **fields)

    def link_report(self, message_id, report_id, by_role, by_id="", added_to=False, note=""):
        """Link a finding to the one Studio report it became (promoted) or was added to (added_to). Claude is the
        promotion owner. The urgent exception: ChatGPT may link its own urgent finding to a report it filed directly.
        Linking again to the same report is a no-op; a different report is refused."""
        message = self.message_or_fail(message_id)
        by_role = _role(by_role)
        report_id = int(report_id)
        if report_id <= 0:
            raise Invalid("Give the Studio report's number.")
        if message["kind"] == "escalation":
            raise Invalid("Escalations aren't promoted; give them an owner and recover them.")
        if message["linked_report_id"]:
            if message["linked_report_id"] == report_id:
                return message
            raise Invalid(f"This finding is already linked to report #{message['linked_report_id']}.")
        urgent_exception = (by_role == "chatgpt" and message["sender_role"] == "chatgpt"
                            and message["severity"] == "urgent")
        if by_role != PROMOTER and not urgent_exception:
            raise Refused("Only Claude promotes a finding (ChatGPT may link its own urgent findings).")
        if message["status"] in CLOSED:
            raise Invalid(f"This message is already {message['status']}.")
        status = "added_to" if added_to else "promoted"
        return self._record(message, status, by_role, by_id, note, None, report_id=report_id,
                            linked_report_id=report_id)

    # Unread ---------------------------------------------------------------------------------------------------------

    def _cursor(self, role, worker_id):
        conn, user = self._conn(), self._user()
        row = conn.execute("SELECT last_seen_id FROM coord_read_cursors WHERE user_id=? AND role=? AND worker_id=?",
                           (user, role, worker_id)).fetchone()
        return int(row["last_seen_id"]) if row else 0

    @staticmethod
    def _who(role, worker_id):
        role = _role(role)
        # Studio #220: the inbox belongs to the lasting agent identity, never a build or slot.
        return role, role

    def _inbox_query(self, select, role, worker_id, after, limit=None):
        conn, user = self._conn(), self._user()
        redeliver_before = time.time() - WAKE_SECONDS[role]
        sql = (f"SELECT {select} FROM coord_messages WHERE user_id=? AND "
               "(id>? OR (status IN ('open','owner_named') AND COALESCE(last_delivered_at,0)<?)) "
               "AND (recipient_role IN (?, 'all') OR (kind='escalation' AND backup_role=? AND "
               "status='owner_named' AND created_at < ? - CASE owner_role "
               "WHEN 'claude' THEN ? WHEN 'codex' THEN ? WHEN 'duet' THEN ? WHEN 'chatgpt' THEN ? "
               "WHEN 'gemini' THEN ? END)) "
               "AND sender_role<>? ORDER BY id")
        # A backup sees an untouched escalation after the owner's own wake window. This is deliberately based on
        # creation time: a paused owner never reads it, so last_delivered_at remains NULL.
        params = [user, after, redeliver_before, role, role, time.time(), WAKE_SECONDS["claude"],
                  WAKE_SECONDS["codex"], WAKE_SECONDS["duet"], WAKE_SECONDS["chatgpt"], WAKE_SECONDS["gemini"], role]
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return conn.execute(sql, params)

    def unread_count(self, role, worker_id=""):
        """How many messages for this role (or all) arrived since this worker last read. No AI, one query."""
        role, worker_id = self._who(role, worker_id)
        return int(self._inbox_query("COUNT(*)", role, worker_id, self._cursor(role, worker_id)).fetchone()[0])

    def read_unread(self, role, worker_id="", limit=20):
        """The next unread messages for this role and worker, oldest first; moves the worker's cursor past them.
        Each worker id has its own cursor, so two Duet workers each see every message once."""
        role, worker_id = self._who(role, worker_id)
        limit = max(1, min(int(limit or 20), 100))
        rows = [self._shape(row) for row in self._inbox_query("*", role, worker_id, self._cursor(role, worker_id),
                                                              limit)]
        if rows:
            now = time.time()
            self._conn().executemany(
                "UPDATE coord_messages SET last_delivered_at=?, delivery_count=delivery_count+1 WHERE id=?",
                [(now, row["id"]) for row in rows])
            self.mark_read(role, worker_id, rows[-1]["id"])
        return rows

    @staticmethod
    def _answer_due(item, since, away, now):
        """(when this message's answer window ends, whether it is on hold), given who can act (Studio #220).

        away maps a role to when it can act again: a timestamp (paused until then) or True (it can't read its inbox
        and nobody knows when: Codex with every slot busy or no PC online). A window doesn't run while its role
        can't act. An escalation whose owner is away runs on its backup's clock, from when the backup first sees it,
        if the backup can act. While nobody who would receive it can act the message is on hold: with a known return
        it waits for that return (overdue then restarts a full window), otherwise it waits UNREACHABLE_GRACE."""
        away = away or {}
        owner = item["owner_role"] or item["recipient_role"]
        if owner not in WAKE_SECONDS:
            return None, False

        def available(role):
            until = away.get(role)
            return not until or (until is not True and float(until) <= now)

        if available(owner):
            return since + WAKE_SECONDS[owner], False
        roles = [owner]
        backup = item.get("backup_role")
        if item["kind"] == "escalation" and backup in WAKE_SECONDS and backup != owner:
            if available(backup):
                # The backup's inbox shows the escalation once the owner's own window has passed since posting.
                return max(since, item["created_at"] + WAKE_SECONDS[owner]) + WAKE_SECONDS[backup], False
            roles.append(backup)
        if any(away.get(role) is not True for role in roles):
            return None, True  # someone returns at a known time; the window restarts then
        return since + UNREACHABLE_GRACE, True

    def overdue(self, now=None, away=None):
        """Unacknowledged deliveries whose answer window elapsed; first retry, then surface to Curtis.
        away: roles that can't act right now (see _answer_due); without it every role counts as on. A message
        held while nobody could act gets a full new window from the first check after someone can act again."""
        now = float(now or time.time())
        conn = self._conn()
        rows = conn.execute(
            "SELECT * FROM coord_messages WHERE status IN ('open','owner_named') "
            "AND curtis_notified_at IS NULL ORDER BY COALESCE(last_delivered_at,created_at)").fetchall()
        due, changed = [], False
        for row in rows:
            item = self._shape(row)
            last_attempt = item["last_delivered_at"] or item["created_at"]
            since = max(last_attempt, float(item.get("clock_from") or 0))
            ends, held = self._answer_due(item, since, away, now)
            if held:
                if not item.get("on_hold"):
                    conn.execute("UPDATE coord_messages SET on_hold=1 WHERE id=?", (item["id"],))
                    changed = True
            elif item.get("on_hold"):
                conn.execute("UPDATE coord_messages SET on_hold=0,clock_from=? WHERE id=?", (now, item["id"]))
                changed = True
                continue
            if ends is None or now < ends:
                continue
            changed = True
            if item["delivery_count"] < 2:
                # Posting is the first delivery opportunity even when a paused owner never polls. Record this
                # retry so the next elapsed window escalates to Curtis instead of returning "redeliver" forever.
                retry_count = max(2, item["delivery_count"] + 1)
                conn.execute("UPDATE coord_messages SET last_delivered_at=?,delivery_count=? WHERE id=?",
                             (now, retry_count, item["id"]))
                due.append(dict(item, action="redeliver"))
            else:
                conn.execute("UPDATE coord_messages SET curtis_notified_at=? WHERE id=?", (now, item["id"]))
                due.append(dict(item, action="notify_curtis"))
        if changed:
            self.db._commit()
        return due

    def answered_notification_keys(self):
        """Notification keys left behind after an unanswered message was subsequently handled."""
        rows = self._conn().execute(
            "SELECT id FROM coord_messages WHERE user_id=? AND curtis_notified_at IS NOT NULL "
            "AND status NOT IN ('open','owner_named')", (self._user(),)).fetchall()
        return [f"coord-unanswered:{row['id']}" for row in rows]

    def incidents(self, limit=20):
        """Open system incidents for Studio's Now (Studio #250): escalations still being recovered, and messages
        nobody answered after redelivery. Newest first, each with its latest event note."""
        conn, user = self._conn(), self._user()
        rows = conn.execute(
            "SELECT * FROM coord_messages WHERE user_id=? AND ((kind='escalation' AND status IN "
            "('detected','owner_named','acknowledged','recovering','blocked')) OR (curtis_notified_at IS NOT NULL "
            "AND status IN ('open','owner_named'))) ORDER BY id DESC LIMIT ?", (user, int(limit))).fetchall()
        out = []
        for row in rows:
            item = self._shape(row)
            last = conn.execute("SELECT note FROM coord_message_events WHERE message_id=? AND note != '' "
                                "ORDER BY id DESC LIMIT 1", (item["id"],)).fetchone()
            item["latest_note"] = last["note"] if last else ""
            out.append(item)
        return out

    def human_actions(self):
        """Escalations that ask Curtis to act and aren't verified recovered yet (Studio #250)."""
        rows = self._conn().execute(
            "SELECT * FROM coord_messages WHERE user_id=? AND kind='escalation' AND human_action != '' "
            "AND status NOT IN ('verified','closed') ORDER BY id", (self._user(),)).fetchall()
        return [self._shape(row) for row in rows]

    def recovered_human_action_keys(self):
        """To-do keys of human-action escalations now verified or closed: they leave his list."""
        rows = self._conn().execute(
            "SELECT id FROM coord_messages WHERE user_id=? AND kind='escalation' AND human_action != '' "
            "AND status IN ('verified','closed')", (self._user(),)).fetchall()
        return [human_action_key(row["id"]) for row in rows]

    def mark_read(self, role, worker_id, up_to_id):
        """Move the cursor forward to up_to_id (never back)."""
        role, worker_id = self._who(role, worker_id)
        conn, user = self._conn(), self._user()
        conn.execute(
            "INSERT INTO coord_read_cursors (user_id,role,worker_id,last_seen_id,updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(user_id,role,worker_id) DO UPDATE SET "
            "last_seen_id=MAX(last_seen_id, excluded.last_seen_id), updated_at=excluded.updated_at",
            (user, role, worker_id, int(up_to_id), time.time()))
        self.db._commit()
        return self._cursor(role, worker_id)
