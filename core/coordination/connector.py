"""Connector tools for agent coordination (Studio #164 step 3, docs/agent_coordination_plan.md).

Each connector client may act only as the roles its sign-in allows: ChatGPT's client as chatgpt, a Claude sign-in as
claude or duet (Claude Code routines and Claude Duet share Claude's sign-in), the Codex worker's device token as
codex. Anything else (Dieter's own chat, an unknown client) can read the policy but not post or move anything.

Messages are information only: they never carry an approval. A policy change that touches Curtis's decisions links
a Studio question he answered himself (answered_by "curtis", and approved where it's an approval question); a
relayed answer from ChatGPT or Claude doesn't count.
"""

import json

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet, connector_app, whole_number
from database import get_current_user_id

from .store import KINDS, RECIPIENTS, ROLES, SEVERITIES, CoordinationStore, Invalid

# Which roles each connector client may act as (user["connector_app"], set by the sign-in).
CLIENT_ROLES = {
    "ChatGPT": ("chatgpt",),
    "Claude": ("claude", "duet"),
    "Codex worker": ("codex",),
}

NOT_AN_APPROVAL = ("Information only: a message never approves anything. Approvals are Studio questions Curtis "
                   "answers himself.")

_state = {"db": None, "store": None}


def configure(db):
    _state.update(db=db, store=CoordinationStore(db, approval_check=curtis_approved))


def _store():
    if _state["store"] is None:
        raise ToolError("Agent coordination isn't set up on this server.")
    return _state["store"]


def curtis_approved(question_id):
    """True only when Curtis himself answered this Studio question, and, if it's an approval question, said yes."""
    conn = _state["db"].connect()
    try:
        row = conn.execute("SELECT answer, answered_by, answered_at, options_json FROM studio_questions WHERE id = ?",
                           (int(question_id),)).fetchone()
    except Exception:  # Studio's tables not made yet
        return False
    if not row or not row["answered_at"] or (row["answered_by"] or "") != "curtis":
        return False
    try:
        requirement = conn.execute("SELECT state FROM studio_approval_requirements WHERE question_id = ?",
                                   (int(question_id),)).fetchone()
    except Exception:
        requirement = None
    if requirement:
        return requirement["state"] == "approved"
    options = json.loads(row["options_json"] or "[]")
    return not options or row["answer"] == options[0]  # a question's first option is the yes


def _admin():
    db, user_id = _state["db"], get_current_user_id()
    user = db.get_user_by_id(user_id) if db and user_id else None
    if not user or dict(user).get("role") != "admin":
        raise ToolError("Agent coordination is for Dieter's admin only.")


def allowed_roles():
    return CLIENT_ROLES.get(connector_app.get() or "", ())


def _acting_role(args, name="role"):
    """The role this call acts as: one the client's sign-in allows (the only one, if it allows one)."""
    allowed = allowed_roles()
    if not allowed:
        raise ToolError("This sign-in can't act as an agent role (ChatGPT, Claude, Codex or Duet only).")
    role = str(args.get(name) or "").strip().lower() or (allowed[0] if len(allowed) == 1 else "")
    if not role:
        raise ToolError(f"Say which role you act as: {', '.join(allowed)}.")
    if role not in allowed:
        raise ToolError(f"This sign-in can act only as {' or '.join(allowed)}, not {role}.")
    return role


def _call(fn):
    _admin()
    try:
        return fn()
    except Invalid as exc:  # Refused is an Invalid too
        raise ToolError(str(exc)) from None


def _message(message):
    if not message:
        return None
    keep = ("id", "sender_role", "sender_id", "recipient_role", "kind", "severity", "title", "body", "evidence",
            "related_report_id", "linked_report_id", "owner_role", "backup_role", "status", "dedup_key",
            "delivery_count", "last_delivered_at", "curtis_notified_at", "created_at", "updated_at",
            "human_action", "human_reason")
    out = {key: message.get(key) for key in keep if key in message}
    out["note"] = NOT_AN_APPROVAL
    return out


def policy_get(args):
    def run():
        key = str(args.get("key") or "team").strip().lower()
        version = args.get("version")
        if key == "team":
            _store().ensure_team_policy()
        policy = _store().policy(key, whole_number(version, "version") if version not in (None, "") else None)
        if not policy:
            return {"key": key, "policy": None, "versions": []}
        return {"key": key, "policy": policy, "versions": _store().policy_versions(key)}
    return _call(run)


def policy_propose(args):
    def run():
        role = _acting_role(args)
        question = args.get("approval_question_id")
        policy = _store().set_policy(args.get("key") or "team", args.get("text"), role, args.get("reason"),
                                     whole_number(question, "approval_question_id") if question else None)
        return {"policy": policy}
    return _call(run)


def post(args):
    def run():
        role = _acting_role(args, "sender_role")
        report = args.get("related_report_id")
        message, created = _store().post(
            role, args.get("recipient_role"), args.get("kind") or "finding", args.get("title"),
            body=args.get("body") or "", severity=args.get("severity") or "medium", evidence=args.get("evidence"),
            related_report_id=whole_number(report, "related_report_id") if report else None,
            dedup_key=args.get("dedup_key") or "", sender_id=args.get("worker_id") or "",
            human_action=args.get("human_action") or "", human_reason=args.get("human_reason") or "")
        if created and message.get("human_action"):
            # Studio #250: an escalation only Curtis can clear goes on his To do now, not at the next hourly pass.
            from core.coordination import incidents
            from core.notify import routes as notify_routes
            notifier = notify_routes.store()
            if notifier is not None:
                incidents.post_human_action(notifier, get_current_user_id(), message)
        return {"message": _message(message), "created": created}
    return _call(run)


def unread(args):
    def run():
        role = _acting_role(args)
        return {"role": role, "worker_id": str(args.get("worker_id") or ""),
                "unread": _store().unread_count(role, args.get("worker_id") or "")}
    return _call(run)


def read(args):
    def run():
        role = _acting_role(args)
        limit = whole_number(args.get("limit") or 20, "limit")
        rows = _store().read_unread(role, args.get("worker_id") or "", limit)
        return {"role": role, "messages": [_message(row) for row in rows],
                "left": _store().unread_count(role, args.get("worker_id") or "")}
    return _call(run)


def set_status(args):
    def run():
        role = _acting_role(args)
        message = _store().set_status(
            whole_number(args.get("message_id"), "message_id"), args.get("status"), role,
            by_id=args.get("worker_id") or "", note=args.get("note") or "", evidence=args.get("evidence"),
            owner_role=args.get("owner_role") or "")
        if message["status"] not in ("open", "owner_named"):
            # A late answer must also withdraw the earlier Today / For you alert.
            from core.notify import routes as notify_routes
            notifier = notify_routes.store()
            if notifier is not None:  # The connector can be configured alone in tests and maintenance scripts.
                notifier.done(get_current_user_id(), f"coord-unanswered:{message['id']}")
                if message["status"] in ("verified", "closed"):  # Studio #250: verified recovery clears his action
                    from core.coordination.store import human_action_key
                    notifier.done(get_current_user_id(), human_action_key(message["id"]))
        return {"message": _message(message), "history": _store().events(message["id"])}
    return _call(run)


def link_report(args):
    def run():
        role = _acting_role(args)
        message = _store().link_report(
            whole_number(args.get("message_id"), "message_id"), whole_number(args.get("report_id"), "report_id"),
            role, by_id=args.get("worker_id") or "", added_to=bool(args.get("added_to")), note=args.get("note") or "")
        return {"message": _message(message)}
    return _call(run)


def _role_param(what):
    return {"type": "string", "enum": list(ROLES), "description": what}


WORKER = {"type": "string", "description": "Your worker id (e.g. claude-duet-task-1); each worker has its own unread "
                                           "cursor."}


def tools():
    return ToolSet("coord", [
        Tool("coord_policy_get", "Read the team policy",
             "The agent team's operating policy (latest version, or one version) and its version history.",
             policy_get, {"key": {"type": "string", "description": "Default team."},
                          "version": {"type": "integer"}}, read_only=True),
        Tool("coord_policy_propose", "Change the team policy",
             "Add a new version of a policy. A change touching what only Curtis decides (spending, deleting, "
             "approvals, appearance, new directions) needs approval_question_id: a Studio question he answered "
             "himself. A message, or a relayed yes, is never an approval.", policy_propose,
             {"key": {"type": "string"}, "text": {"type": "string"}, "reason": {"type": "string"},
              "role": _role_param("The role you act as (your sign-in decides which you may use)."),
              "approval_question_id": {"type": "integer"}}, ("text", "reason")),
        Tool("coord_post", "Post a finding or message",
             "Send a finding, message or escalation to a role (or all). Give a dedup_key so a retry never makes a "
             "second copy. Agent-owned problems (outages, unanswered messages, blocked reviews) show on Studio's "
             "Now as system incidents, never on Curtis's To do. Only when he alone can clear an escalation, give "
             "human_action (exactly what he must do) and human_reason (why the agents can't); that goes on his To "
             "do until the escalation is verified or closed. " + NOT_AN_APPROVAL, post,
             {"sender_role": _role_param("The role you post as (your sign-in decides which you may use)."),
              "recipient_role": {"type": "string", "enum": list(RECIPIENTS)},
              "kind": {"type": "string", "enum": list(KINDS)},
              "severity": {"type": "string", "enum": list(SEVERITIES)},
              "title": {"type": "string"}, "body": {"type": "string"}, "evidence": STRINGS,
              "related_report_id": {"type": "integer"}, "dedup_key": {"type": "string"}, "worker_id": WORKER,
              "human_action": {"type": "string", "description": "Escalations only: what Curtis himself must do."},
              "human_reason": {"type": "string", "description": "Escalations only: why the agents can't do it."}},
             ("recipient_role", "title")),
        Tool("coord_unread", "Count unread messages",
             "How many messages for your role (or all) arrived since this worker last read. No AI, one query: an "
             "empty check costs nothing.", unread,
             {"role": _role_param("Your role."), "worker_id": WORKER}, read_only=True),
        Tool("coord_read", "Read unread messages",
             "The next unread messages for your role and worker, oldest first. Reading moves this worker's cursor "
             "past them.", read,
             {"role": _role_param("Your role."), "worker_id": WORKER, "limit": {"type": "integer"}}),
        Tool("coord_set_status", "Move a message on",
             "Acknowledge, reject (Claude only, with a reason) or resolve a finding; move an escalation through "
             "owner_named, acknowledged, recovering, verified (with evidence), closed or blocked.", set_status,
             {"message_id": {"type": "integer"}, "status": {"type": "string"},
              "role": _role_param("The role you act as."), "worker_id": WORKER, "note": {"type": "string"},
              "evidence": STRINGS, "owner_role": {"type": "string", "enum": list(ROLES)}},
             ("message_id", "status")),
        Tool("coord_link_report", "Link a finding to its Studio report",
             "Record the one Studio report a finding became (promoted) or was added to (added_to=true). Claude is "
             "the promotion owner; ChatGPT may link only its own urgent finding to a report it filed.", link_report,
             {"message_id": {"type": "integer"}, "report_id": {"type": "integer"},
              "role": _role_param("The role you act as."), "worker_id": WORKER, "added_to": {"type": "boolean"},
              "note": {"type": "string"}}, ("message_id", "report_id")),
    ])
