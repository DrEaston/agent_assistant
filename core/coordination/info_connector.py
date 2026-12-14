"""Connector tools for shared information requests (Studio #206, docs/shared_information_requests_plan.md).

Separate from Studio builds: nothing here starts a build, changes a repository, contacts anyone or spends money.
Each client acts only as the roles its sign-in allows (same rules as agent coordination).
"""

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet, whole_number

from . import connector as coord
from .info_requests import ANSWER_KINDS, PROVENANCE, TARGETS, InfoRequests
from .store import ROLES, CoordinationStore, Invalid

_state = {"store": None}

STANDING_POLICY = (
    "Standing policy for every agent: before advising or researching on a project, retrieve its shared context "
    "(assistant project notes, info_request_list). After work, save material decisions, constraints, short attributed "
    "quotes, evidence, unresolved questions and handoffs as a project note. Label statements user_statement, "
    "agent_inference or verified_source. Summarize; never copy whole transcripts. No secrets or needless personal "
    "data. Never claim access to another AI's private chat: ask for its own summary, or answer kind=inaccessible.")


def inbox_dispatchers(coordination_store):
    """One delivery lane per agent role: a short pointer in that agent's existing coordination inbox.
    No build, no provider call, no external contact, no spending. The agent confirms with info_request_ack."""
    def lane(role):
        def deliver(request):
            if request["sender_role"] == role:
                return False
            coordination_store.post(
                request["sender_role"], role, "message", f"Information request #{request['id']}",
                body=("Answer with info_request_get / info_request_claim / info_request_respond (no build needed). "
                      f"Confirm you have it with info_request_ack. Project {request['project_id']}: "
                      f"{(request['question'] or '')[:300]}"),
                dedup_key=f"info-request-{request['id']}-{role}", sender_id="info-requests")
            return True
        return deliver
    return {role: lane(role) for role in ROLES}


def configure(db, dispatchers=None):
    if dispatchers is None:
        dispatchers = inbox_dispatchers(CoordinationStore(db))
    _state["store"] = InfoRequests(db, dispatchers)


def _store():
    if _state["store"] is None:
        raise ToolError("Information requests aren't set up on this server.")
    return _state["store"]


def _brief(request):
    keep = ("id", "project_id", "question", "context", "sources", "sender_role", "target_role", "fallback_role",
            "status", "delivery_deadline", "response_deadline", "lease_until", "claimant_role", "claimant_id",
            "close_reason", "created_at", "updated_at")
    return {key: request.get(key) for key in keep}


def create(args):
    def run():
        role = coord._acting_role(args, "role")
        request, created = _store().create(
            role, args.get("project_id"), args.get("question"), args.get("target_role") or "any",
            context=args.get("context") or "", sources=args.get("sources"), fallback_role=args.get("fallback_role") or "",
            response_seconds=args.get("response_seconds"), dedup_key=args.get("dedup_key") or "",
            sender_id=args.get("worker_id") or "")
        return {"request": _brief(request), "created": created, "policy": STANDING_POLICY}
    return coord._call(run)


def list_requests(args):
    def run():
        role = coord._acting_role(args, "role")
        project = args.get("project_id")
        rows = _store().list(role, whole_number(project, "project_id") if project else None,
                             args.get("status") or "", args.get("limit") or 50)
        return {"role": role, "requests": [_brief(row) for row in rows], "policy": STANDING_POLICY}
    return coord._call(run)


def get(args):
    def run():
        role = coord._acting_role(args, "role")
        return _store().read(whole_number(args.get("request_id"), "request_id"), role)
    return coord._call(run)


def claim(args):
    def run():
        role = coord._acting_role(args, "role")
        request, claimed = _store().claim(whole_number(args.get("request_id"), "request_id"), role,
                                          args.get("worker_id") or "", args.get("lease_seconds"))
        return {"claimed": claimed, "request": _brief(request)}
    return coord._call(run)


def acknowledge(args):
    def run():
        role = coord._acting_role(args, "role")
        request_id = whole_number(args.get("request_id"), "request_id")
        request = _store().acknowledge(request_id, role, args.get("worker_id") or "")
        # The inbox pointer and the request are one delivery. Clear the pointer too, or its independent overdue
        # check can falsely tell Curtis that an already-acknowledged request was ignored.
        coordination = coord._store()
        message, _ = coordination.post(request["sender_role"], role, "message",
                                       f"Information request #{request_id}",
                                       dedup_key=f"info-request-{request_id}-{role}", sender_id="info-requests")
        if message["status"] == "open":
            coordination.set_status(message["id"], "acknowledged", role, args.get("worker_id") or "",
                                    "information request delivery acknowledged")
        return {"request": _brief(request)}
    return coord._call(run)


def respond(args):
    def run():
        role = coord._acting_role(args, "role")
        return _store().respond(
            whole_number(args.get("request_id"), "request_id"), role, args.get("kind") or "answer",
            args.get("answer"), worker_id=args.get("worker_id") or "", sources=args.get("sources"),
            statements=args.get("statements"), limitations=args.get("limitations") or "",
            supersedes=args.get("supersedes"))
    return coord._call(run)


def close(args):
    def run():
        role = coord._acting_role(args, "role")
        request = _store().close(whole_number(args.get("request_id"), "request_id"), role, args.get("reason"),
                                 args.get("worker_id") or "", bool(args.get("unavailable")),
                                 bool(args.get("release")))
        return {"request": _brief(request)}
    return coord._call(run)


ROLE = {"type": "string", "enum": list(ROLES), "description": "The role you act as (your sign-in decides)."}
WORKER = {"type": "string", "description": "Your worker id."}
NOT_A_BUILD = " This is not a Studio build: it never edits code, contacts anyone or spends money."


def tools():
    return ToolSet("info", [
        Tool("info_request_create", "Ask a project question",
             "Ask another agent a question about a project and get a sourced answer, without filing a build. "
             "Delivery is attempted at once, with a bounded wait and one fallback. A repeat with the same dedup_key "
             "returns the first request." + NOT_A_BUILD, create,
             {"role": ROLE, "project_id": {"type": "integer"}, "question": {"type": "string"},
              "context": {"type": "string", "description": "Short context, not a transcript."},
              "sources": STRINGS, "target_role": {"type": "string", "enum": list(TARGETS)},
              "fallback_role": {"type": "string", "enum": list(ROLES)},
              "response_seconds": {"type": "integer", "description": "Answer window, 60 s to 7 days."},
              "dedup_key": {"type": "string"}, "worker_id": WORKER}, ("project_id", "question")),
        Tool("info_request_list", "List information requests",
             "Requests your role sent or may answer, by project or status. No AI; cheap to call often.", list_requests,
             {"role": ROLE, "project_id": {"type": "integer"}, "status": {"type": "string"},
              "limit": {"type": "integer"}}, read_only=True),
        Tool("info_request_get", "Read an information request",
             "The request, every response with its sources and provenance labels, and the audit events.", get,
             {"role": ROLE, "request_id": {"type": "integer"}}, ("request_id",), read_only=True),
        Tool("info_request_claim", "Claim an information request",
             "Take a request for a bounded lease so nobody else answers it too. Says who holds it if taken.", claim,
             {"role": ROLE, "request_id": {"type": "integer"}, "worker_id": WORKER, "lease_seconds": {"type": "integer"}},
             ("request_id",)),
        Tool("info_request_ack", "Acknowledge delivery",
             "Confirm you received a delivered request, before doing any work on it.", acknowledge,
             {"role": ROLE, "request_id": {"type": "integer"}, "worker_id": WORKER}, ("request_id",)),
        Tool("info_request_respond", "Answer an information request",
             "Add a sourced answer and save a short project note linking it. kind answer needs statements labelled "
             + ", ".join(PROVENANCE) + " and sources; kind missing or inaccessible needs the source you tried "
             "(sources) and why (limitations). Never invent an answer or claim access to another AI's private chat.",
             respond,
             {"role": ROLE, "request_id": {"type": "integer"}, "kind": {"type": "string", "enum": list(ANSWER_KINDS)},
              "answer": {"type": "string"}, "sources": STRINGS, "limitations": {"type": "string"},
              "statements": {"type": "array", "items": {"type": "object", "properties": {
                  "text": {"type": "string"}, "label": {"type": "string", "enum": list(PROVENANCE)}}}},
              "supersedes": {"type": "integer", "description": "A response of yours this one corrects."},
              "worker_id": WORKER}, ("request_id", "answer")),
        Tool("info_request_close", "Close an information request",
             "The requester closes it; the claimant can release it (release=true) or mark it unavailable.", close,
             {"role": ROLE, "request_id": {"type": "integer"}, "reason": {"type": "string"},
              "release": {"type": "boolean"}, "unavailable": {"type": "boolean"}, "worker_id": WORKER},
             ("request_id", "reason")),
    ])
