"""Studio tools for Claude and ChatGPT (core/connector): read the problem reports Curtis jots down with "Report a
problem" inside Dieter, mark them done once they're fixed, and pass on a build request he asks an assistant to send.
Admins only, like the Studio pages."""

import os
import re

from core import conversations
from core.reviews import Invalid as ReviewInvalid
from core.connector.tools import Tool, ToolError, ToolSet, site_url, whole_minutes, whole_number
from database import get_current_user_id

from . import health, merges, routes
from .store import PRIORITIES, STATUSES, Invalid


def _admin():
    user = routes._state["db"].get_user_by_id(get_current_user_id()) if get_current_user_id() else None
    if not user or dict(user).get("role") != "admin":
        raise ToolError("Studio reports are for Dieter's admin only.")


def _brief(report):
    brief = {"id": report["id"], "title": report.get("title") or "", "status": report["status_label"],
             "area": report.get("area") or "", "page": report.get("page_url") or "",
             "created": report["created"], "url": site_url(f"{routes.BASE}/{report['id']}"),
             "priority": report.get("priority", "normal")}
    if report.get("after"):
        brief["after"] = report["after"]
    if report.get("blocked_by"):
        brief["blocked_by"] = report["blocked_by"]  # not done yet: don't start this one before them
    if report.get("open_questions"):
        brief["questions_for_him"] = report["open_questions"]
    return brief


def _question_view(q):
    view = {"question_id": q["id"], "report_id": q["report_id"], "question": q["question"]}
    for name in ("options", "recommended", "context", "action_label", "destination_url"):
        if q.get(name):
            view[name] = q[name]
    if q.get("report_title"):
        view["report_title"] = q["report_title"]
    if q.get("answered_at"):
        view.update(answer=q["answer"], answered=q["answered_at"])
    return view


def list_reports(args):
    _admin()
    which = args.get("show") or "active"
    if which not in ("active", "done", "all"):
        raise ToolError("show is active, done or all.")
    return {"reports": [_brief(r) for r in routes.store().reports(which)]}


def _report(report_id):
    report = routes.store().report(whole_number(report_id, "report_id"))
    if not report:
        raise ToolError(f"There's no Studio report {report_id}. Use studio_list_reports to find one.")
    return report


def get_report(args):
    _admin()
    report = _report(args.get("report_id"))
    regression = routes.store().regression(report["id"])
    return dict(_brief(report), regression={k: regression[k] for k in ("regression", "caused_by_report",
                                                                        "caused_by_pr", "fixed_by_pr", "note")}, text=report.get("raw_feedback") or "", page_title=report.get("page_title") or "",
                reporter=report.get("reporter_name") or "",
                questions=[_question_view(q) for q in routes.store().questions(report["id"])],
                history=[{"what": h.get("action") or "", "note": h.get("summary") or "", "when": h.get("created_at") or ""}
                         for h in report["history"] if isinstance(h, dict)][-10:])


def set_status(args):
    _admin()
    report = _report(args.get("report_id"))
    status = args.get("status")
    note = (args.get("note") or "").strip()[:3000]
    if not status:
        # A note on its own keeps the report's status (Dec 9: notes without a status were closing open reports).
        if not note:
            raise ToolError("Give a status, a note, or both.")
        result = routes.store().add_note(report["id"], note, "status")
        return dict(_brief(routes.store().report(report["id"])), **result)
    if status not in STATUSES:
        raise ToolError(f"status is one of: {', '.join(STATUSES)}.")
    try:
        result = routes.store().set_status(report["id"], status, note)
    except Invalid as exc:
        raise ToolError(str(exc))
    return dict(_brief(routes.store().report(report["id"])), **result)


def _store_call(fn):
    try:
        return fn()
    except Invalid as exc:
        raise ToolError(str(exc))


def ask(args):
    """An assistant needs Curtis to decide something on a report: one question, saved on the report, with a push."""
    _admin()
    report = _report(args.get("report_id"))
    who = str(args.get("assistant") or "").strip().lower()
    if who not in ASSISTANTS:
        raise ToolError("assistant should be chatgpt or claude (who is asking).")
    options = args.get("options") or []
    if not isinstance(options, list):
        raise ToolError("options is a list of short answers he can tap.")
    q = _store_call(lambda: routes.store().ask(report["id"], args.get("question"), options,
                                               args.get("recommended") or "", args.get("context") or "", who,
                                               args.get("action_label") or "", args.get("destination_url") or ""))
    routes.post_question(q)
    return {"asked": True, "question_id": q["id"], "report": _brief(routes.store().report(report["id"])),
            "message": "Saved on the report, which now shows Waiting on you. It's in his For you list with a push and "
                       "in Answer my questions; his answer goes in the report's history and the report goes back to "
                       "In progress. Don't wait for it: move on or stop."}


def open_questions(args):
    _admin()
    waiting = routes.store().open_questions()
    return {"questions": [_question_view(q) for q in waiting],
            "walk_through": site_url(f"{routes.BASE}/questions")}


def answer(args):
    """Relay an answer from a chat without treating the assistant as Curtis."""
    _admin()
    question_id = whole_number(args.get("question_id"), "question_id")
    who = str(args.get("assistant") or "assistant").strip().lower()
    if args.get("assistant") and who not in ASSISTANTS:
        raise ToolError("assistant should be chatgpt or claude (who is relaying the answer).")
    saved = _store_call(lambda: routes.answer_question(question_id, args.get("answer"), by=who))
    report = routes.store().report(saved["report_id"])
    return {"saved": True, "report": _brief(report), "questions_left_on_report": saved["left_on_report"],
            "claude_started": saved["build"]["started"], "waiting_its_turn": saved["build"]["queued"]}


def put_review(args):
    """Create or replace the private phone review for one Studio report."""
    _admin()
    report = _report(args.get("report_id"))
    items = args.get("items") or []
    if not isinstance(items, list):
        raise ToolError("items is a list of proposed answers.")
    try:
        review_id = routes.review_store().put(get_current_user_id(), "studio", str(report["id"]),
                                              str(args.get("title") or "Review")[:200], items)
    except ReviewInvalid as exc:
        raise ToolError(str(exc))
    path = f"/reviews/{review_id}"
    return {"review_id": review_id, "url": site_url(path), "destination_url": path,
            "message": "The private phone review is ready. Attach destination_url and a short action_label to a "
                       "Studio question so it appears in For you."}


def get_review(args):
    """Return saved Keep/Change decisions to the agent doing the originating work."""
    _admin()
    review_id = whole_number(args.get("review_id"), "review_id")
    review = routes.review_store().get(review_id, get_current_user_id())
    if not review or review.get("source_type") != "studio":
        raise ToolError("Review not found.")
    return routes.review_store().summary(review)


def set_priority(args):
    _admin()
    report = _report(args.get("report_id"))
    after = args.get("after")
    if after is not None and not isinstance(after, list):
        raise ToolError("after is a list of report numbers, e.g. [63].")
    _store_call(lambda: routes.store().set_order(report["id"], priority=args.get("priority") or None, after=after))
    return _brief(routes.store().report(report["id"]))


def set_area(args):
    """Move a report to another area (Studio #195), e.g. build-system work to Build system."""
    _admin()
    from apps.pipeline import studio_area_options

    report = _report(args.get("report_id"))
    _store_call(lambda: routes.store().set_area(report["id"], args.get("area"), allowed=studio_area_options()))
    return _brief(routes.store().report(report["id"]))


def start_now(args):
    """Only when he asks: hand a report to Claude Code now (Studio's Start now button)."""
    _admin()
    report = _report(args.get("report_id"))
    result = _store_call(lambda: routes.start_report(report["id"]))
    if result.get("chat_id"):
        result["conversation"] = site_url(f"/chat/{result['chat_id']}")
    return dict(result, report=_brief(routes.store().report(report["id"])))


def set_codex_slots(args):
    """When he asks: how many Codex builds his PC runs at once (Studio #191)."""
    _admin()
    builds = _duet_builds()
    try:
        builds.set_codex_slots(get_current_user_id(), whole_number(args.get("slots"), "slots"))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return builds.codex_slots_summary(get_current_user_id())


def _recovery():
    from core.chat import routes as chat_routes
    return chat_routes.usage_recovery()


def _recovery_call(fn):
    from core.chat.usage_recovery import RecoveryError
    try:
        return fn()
    except RecoveryError as exc:
        raise ToolError(str(exc)) from exc


def usage_diagnostics(args):
    """Read-only: why each runner can or can't take work (windows, sources, freshness, reserve, capacity)."""
    _admin()
    return _recovery_call(lambda: _recovery().diagnose(get_current_user_id(), args.get("runner") or None))


def usage_refresh(args):
    """Ask for a real usage reading now. Idempotent; no model call, no spend, no limit changes."""
    _admin()
    who = str(args.get("assistant") or "assistant").strip().lower()[:40]
    return _recovery_call(lambda: _recovery().request_refresh(
        get_current_user_id(), args.get("runner"), who, str(args.get("reason") or "")))


def usage_refresh_status(args):
    _admin()
    return _recovery_call(lambda: _recovery().status(args.get("correlation_id")))


def usage_reevaluate(args):
    """Ask the scheduler to look again at a runner with its ordinary rules. Never forces a start."""
    _admin()
    return _recovery_call(lambda: _recovery().reconcile(get_current_user_id(), args.get("runner") or None))


def _duet_builds():
    from core.chat import routes as chat_routes
    return chat_routes.builds()


def _duet_packet(build):
    return {"build_id": build["id"], "lease_token": build["lease_token"],
            "lease_until": build["lease_until"], "packet": _duet_builds().for_run(build["id"])}


def runner_claim(args):
    _admin()
    provider = str(args.get("provider") or "").strip()
    worker_id = str(args.get("worker_id") or "").strip()
    build = _duet_builds().runner_claim(provider, worker_id, str(args.get("model") or ""),
                                        args.get("capabilities") if isinstance(args.get("capabilities"), dict) else {})
    return ({"claimed": True, "provider": provider, **_duet_packet(build)} if build else
            {"claimed": False, "provider": provider, "message": "No eligible work is ready."})


def runner_renew(args):
    _admin()
    build_id = whole_number(args.get("build_id"), "build_id")
    if not _duet_builds().runner_renew(args.get("provider"), build_id, args.get("lease_token"),
                                      args.get("worker_id"), args.get("progress") or ""):
        raise ToolError("That runner lease is missing, expired, or no longer active.")
    return _duet_packet(_duet_builds()._row(build_id))


def runner_release(args):
    _admin()
    if not _duet_builds().runner_release(args.get("provider"), whole_number(args.get("build_id"), "build_id"),
                                         args.get("lease_token"), args.get("worker_id"), args.get("reason") or "",
                                         args.get("capability") is True):
        raise ToolError("That runner lease is missing, expired, or no longer active.")
    return {"released": True}


def runner_finish(args):
    _admin()
    build_id = whole_number(args.get("build_id"), "build_id")
    row = _duet_builds()._row(build_id)
    if (row and row.get("user_id") == get_current_user_id()
            and row.get("builder_lane") == str(args.get("provider") or "")
            and row.get("claimed_by_worker") == str(args.get("worker_id") or "")[:100]
            and row.get("lease_token") == str(args.get("lease_token") or "")
            and row.get("status") in ("replied", "failed", "stopped")):
        return {"completed": True, "status": row["status"]}
    if not _duet_builds().runner_renew(args.get("provider"), build_id, args.get("lease_token"),
                                      args.get("worker_id")):
        raise ToolError("That runner lease is missing, expired, or no longer active.")
    reply = args.get("result")
    if not isinstance(reply, dict):
        raise ToolError("result is the structured Dieter build reply object.")
    from core.chat import routes as chat_routes
    response = chat_routes.build_update(build_id, reply, os.environ.get("DIETER_BUILD_TOKEN", ""),
                                        str(args.get("worker_id") or ""),
                                        str(args.get("lease_token") or ""))
    if getattr(response, "status_code", 200) >= 400:
        raise ToolError("Dieter rejected the structured build reply.")
    row = _duet_builds()._row(build_id)
    if row and row.get("status") in ("replied", "failed", "stopped"):
        _duet_builds()._set(build_id, lease_until=0)
    return {"completed": True, "status": (row or {}).get("status")}


def duet_claim(args):
    _admin()
    worker_id = str(args.get("worker_id") or "").strip()
    model = str(args.get("model") or "")
    build = _duet_builds().duet_claim(worker_id, model)
    if not build:
        for report in routes.ready_reports():
            if report.get("builder_lane") == "claude_duet":
                routes.start_report(report["id"])
                break
        build = _duet_builds().duet_claim(worker_id, model)
    return ({"claimed": True, **_duet_packet(build)} if build else
            {"claimed": False, "message": "No eligible Claude Duet work is ready."})


def duet_progress(args):
    _admin()
    build_id = whole_number(args.get("build_id"), "build_id")
    if not _duet_builds().duet_renew(build_id, args.get("lease_token"), args.get("worker_id"),
                                     args.get("progress") or ""):
        raise ToolError("That Claude Duet lease is missing, expired, or no longer active. Claim again.")
    return _duet_packet(_duet_builds()._row(build_id))


def duet_release(args):
    _admin()
    if not _duet_builds().duet_release(whole_number(args.get("build_id"), "build_id"),
                                       args.get("lease_token"), args.get("worker_id"),
                                       args.get("reason") or "Not buildable"):
        raise ToolError("That Claude Duet lease is missing, expired, or no longer active.")
    return {"released": True}


def duet_complete(args):
    _admin()
    build_id = whole_number(args.get("build_id"), "build_id")
    row = _duet_builds()._row(build_id)
    worker_id = str(args.get("worker_id") or "")[:100]
    lease_token = str(args.get("lease_token") or "")
    if (row and row.get("user_id") == get_current_user_id() and row.get("builder_lane") == "claude_duet"
            and row.get("claimed_by_worker") == worker_id and row.get("lease_token") == lease_token
            and row.get("status") in ("replied", "failed", "stopped")):
        return {"completed": True, "status": row["status"]}
    if not _duet_builds().duet_renew(build_id, lease_token, worker_id):
        raise ToolError("That Claude Duet lease is missing, expired, or no longer active.")
    reply = args.get("result")
    if not isinstance(reply, dict):
        raise ToolError("result is the structured Dieter build reply object.")
    from core.chat import routes as chat_routes
    # Pass the headers as plain strings: called directly, their defaults are FastAPI Header objects, which the
    # Codex fence would read as a worker id and refuse Duet's reply (Studio #180).
    response = chat_routes.build_update(build_id, reply, os.environ.get("DIETER_BUILD_TOKEN", ""), "", "")
    if getattr(response, "status_code", 200) >= 400:
        raise ToolError("Dieter rejected the structured build reply.")
    row = _duet_builds()._row(build_id)
    if row and row.get("status") in ("replied", "failed", "stopped"):
        _duet_builds()._set(build_id, lease_until=0)
    return {"completed": True, "status": (row or {}).get("status")}


def list_conversations(args):
    _admin()
    limit = args.get("limit") or 20
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ToolError("limit is a whole number from 1 to 100.")
    return {"conversations": conversations.recent(routes._state["db"], limit=limit,
                                                  contains=(args.get("contains") or "").strip(),
                                                  page=(args.get("page") or "").strip())}


ASSISTANTS = {"chatgpt": "ChatGPT", "claude": "Claude"}


def _text(args, name, limit, required=True):
    value = str(args.get(name) or "").strip()[:limit]
    if required and not value:
        raise ToolError(f"{name} is required.")
    return value


BUILD_SYSTEM_WORDS = re.compile(
    r"\b(studio|build system|builds?|lanes?|workers?|usage|deploys?|duet|codex|automerge|regression files?)\b")


def _guess_area(title, args):
    """Requests about Studio, builds, workers or usage default to the Build system area (Studio #195); others stay
    Not sure. Whole words only, so "plane" isn't a lane and "rebuilds" isn't a build."""
    text = " ".join([title, str(args.get("what") or "")[:400]]).lower()
    return "Build system" if BUILD_SYSTEM_WORDS.search(text) else "Not sure"


def request_change(args):
    """An assistant passes on something Curtis wants built: a Studio report Claude Code picks up like his own."""
    _admin()
    who = ASSISTANTS.get(str(args.get("assistant") or "").strip().lower())
    if not who:
        raise ToolError("assistant should be chatgpt or claude (who is sending this).")
    title = " ".join(_text(args, "title", 120).split())
    parts = [f"Sent by {who} for Curtis.", "", "## What he wants", _text(args, "what", 6000), "",
             "## How he'll know it works", _text(args, "done_when", 2000)]
    details = _text(args, "details", 20000, required=False)
    if details:
        parts += ["", "## Details (data, examples, constraints)", details]
    area = " ".join(_text(args, "area", 60, required=False).split())
    if not area or area.lower() == "not sure":
        area = _guess_area(title, args)
    db = routes._state["db"]
    priority, after = args.get("priority") or None, args.get("after")
    if priority is not None and priority not in PRIORITIES:
        raise ToolError(f"priority is one of: {', '.join(PRIORITIES)}.")
    if after is not None and not isinstance(after, list):
        raise ToolError("after is a list of report numbers, e.g. [63].")
    from . import intake
    full_title, detail = f"[{who}] {title}", "\n".join(parts)

    def create():
        return db.add_app_feedback_report(title=full_title, area=area, page_url="",
                                          page_title=f"Request from {who}", reporter_name=f"{who} (for Curtis)",
                                          reporter_email="", raw_feedback=detail)

    result = _store_call(lambda: intake.file_request(
        routes.store(), title=full_title, detail=detail, area=area, source=who.lower(), create=create,
        add_to=args.get("add_to"), new_anyway=args.get("new_anyway", ""),
        parallel_ok=args.get("parallel_ok", ""), needs_ok=args.get("needs_ok") or [],
        expense_proposal=args.get("expense_proposal")))
    if not result.get("created"):
        return result
    report_id = result["report_id"]
    if priority or after is not None:
        order = _store_call(lambda: routes.store().set_order(report_id, priority=priority, after=after))
        result["after"] = order["after"]
    result.update(status="open", url=site_url(f"{routes.BASE}/{report_id}"))
    return result


REPORT_ID = {"report_id": {"type": "integer", "description": "From studio_list_reports."}}
AFTER = {"type": "array", "items": {"type": "integer"},
         "description": "Optional: report numbers this one goes after (not started until they're done). [] clears."}


def ready_to_merge(args):
    """Claude Code: a change it opened passed its tests; put it in For you (with a push) until it's merged."""
    _admin()
    from core.notify import routes as notify_routes

    number = whole_number(args.get("pull_request"), "pull_request")
    title = " ".join(str(args.get("title") or "").split())
    if not title:
        raise ToolError("Give the change a short title, as he'd say it.")
    posted = merges.post_ready(notify_routes.store(), get_current_user_id(), number, title, args.get("what") or "",
                               whole_minutes(args.get("minutes")))
    if not posted:
        return {"posted": False, "message": "Dieter did not ask Curtis to merge it. The pull request is closed, "
                                             "still waiting for its risk label, or high risk and reserved for the "
                                             "independent-review gate."}
    return {"posted": True, "message": "It's in For you, with a push to his phone (outside quiet hours). It goes "
                                       "away by itself once the pull request is merged or closed."}


def set_regression(args):
    """Mark a report as a regression (or not) and record what broke it (Studio #113)."""
    _admin()
    report = _report(args.get("report_id"))
    if "regression" not in args:
        raise ToolError("regression is true or false.")
    who = str(args.get("assistant") or "claude").strip().lower()
    saved = _store_call(lambda: routes.store().set_regression(
        report["id"], bool(args.get("regression")), args.get("caused_by_report"), args.get("caused_by_pr"),
        args.get("fixed_by_pr"), args.get("note"), by=who if who in ASSISTANTS else "claude"))
    return {"report_id": report["id"], **{k: saved[k] for k in ("regression", "caused_by_report", "caused_by_pr",
                                                                "fixed_by_pr", "note")},
            "message": "Saved. It counts on Studio's Now under Regressions."}


def recent_errors(args):
    """Dieter's own recent errors (core/errors.py): where, what kind, which code. Never his data."""
    _admin()
    from core import errors

    return {"errors": errors.recent(max(1, min(int(args.get("limit") or 30), 200)))}


def health_diagnostic(args):
    """Admin-only live validation for Studio's production health system."""
    _admin()
    try:
        return health.run_diagnostic(routes.store(), args.get("action"))
    except ValueError as exc:
        raise ToolError(str(exc))


def tools():
    return ToolSet("studio", [
        Tool("studio_usage_diagnostics", "Why a runner is blocked",
             "Read-only. For each build runner (or one): the allowance windows that apply, where each reading came from, "
             "how old it is, reset times, the reserve, configured versus actual capacity and the exact blocking reason.",
             usage_diagnostics, {"runner": {"type": "string", "description": "claude, codex or claude_duet; omit for all."}},
             read_only=True),
        Tool("studio_usage_refresh", "Refresh a runner's usage now",
             "Queue a real usage reading for a runner (the PC worker collects it; no model call and no spend). Repeats "
             "join the open request. Returns a correlation id; poll studio_usage_refresh_status. It cannot set numbers, "
             "limits or reserves.", usage_refresh,
             {"runner": {"type": "string"}, "reason": {"type": "string"}, "assistant": {"type": "string"}},
             ("runner",)),
        Tool("studio_usage_refresh_status", "Usage refresh status",
             "State of a refresh (queued, accepted, succeeded, failed), its audit trail and what the scheduler said "
             "afterwards.", usage_refresh_status, {"correlation_id": {"type": "string"}},
             ("correlation_id",), read_only=True),
        Tool("studio_usage_reevaluate", "Re-evaluate a runner",
             "Ask the scheduler to look again at a runner with its normal rules (admission, claims, leases and approvals "
             "still apply). Returns whether it can run and, if not, why.", usage_reevaluate,
             {"runner": {"type": "string"}}),
        Tool("studio_runner_claim", "Claim runner work",
             "Claim work through the shared provider-keyed runner path.", runner_claim,
             {"provider": {"type": "string"}, "worker_id": {"type": "string"},
              "model": {"type": "string"}, "capabilities": {"type": "object"}},
             ("provider", "worker_id")),
        Tool("studio_runner_renew", "Renew runner work",
             "Renew an owned runner lease and optionally post progress.", runner_renew,
             {"provider": {"type": "string"}, "build_id": {"type": "integer"},
              "lease_token": {"type": "string"}, "worker_id": {"type": "string"},
              "progress": {"type": "string"}}, ("provider", "build_id", "lease_token", "worker_id")),
        Tool("studio_runner_finish", "Finish runner work",
             "Submit the standard structured reply through the shared finish path.", runner_finish,
             {"provider": {"type": "string"}, "build_id": {"type": "integer"},
              "lease_token": {"type": "string"}, "worker_id": {"type": "string"},
              "result": {"type": "object"}}, ("provider", "build_id", "lease_token", "worker_id", "result")),
        Tool("studio_runner_release", "Release runner work",
             "Release an attempt; capability=true prevents the same provider from receiving it again.", runner_release,
             {"provider": {"type": "string"}, "build_id": {"type": "integer"},
              "lease_token": {"type": "string"}, "worker_id": {"type": "string"},
              "reason": {"type": "string"}, "capability": {"type": "boolean"}},
             ("provider", "build_id", "lease_token", "worker_id", "reason")),
        Tool("studio_duet_claim", "Claim Claude Duet work",
             "Claude Duet only: atomically lease the next eligible assigned Studio report and return its normal "
             "build packet. Retrying returns that worker's active lease.", duet_claim,
             {"worker_id": {"type": "string"}, "model": {"type": "string"}}, ("worker_id",)),
        Tool("studio_duet_progress", "Renew Claude Duet work",
             "Claude Duet only: renew an active lease and optionally append one short progress line.", duet_progress,
             {"build_id": {"type": "integer"}, "lease_token": {"type": "string"},
              "worker_id": {"type": "string"},
              "progress": {"type": "string"}}, ("build_id", "lease_token", "worker_id")),
        Tool("studio_duet_complete", "Complete Claude Duet work",
             "Claude Duet only: submit the standard structured build reply through the normal completion path.",
             duet_complete, {"build_id": {"type": "integer"}, "lease_token": {"type": "string"},
                              "worker_id": {"type": "string"},
                              "result": {"type": "object"}},
             ("build_id", "lease_token", "worker_id", "result")),
        Tool("studio_duet_release", "Release Claude Duet work",
             "Claude Duet only: end an attempt before code changes when the packet is not buildable.", duet_release,
             {"build_id": {"type": "integer"}, "lease_token": {"type": "string"},
              "worker_id": {"type": "string"},
              "reason": {"type": "string"}}, ("build_id", "lease_token", "worker_id", "reason")),
        Tool("studio_list_reports", "Studio reports",
             "Problems and change requests Curtis jotted down with \"Report a problem\" inside Dieter, newest first: "
             "title, status, app area and the page he was on.", list_reports,
             {"show": {"type": "string", "enum": ["active", "done", "all"],
                       "description": "active (default), done, or all."}}, read_only=True),
        Tool("studio_get_report", "Read a Studio report",
             "One report in full: what he wrote, the page he was on, and its history.", get_report, REPORT_ID,
             ("report_id",), read_only=True),
        Tool("studio_recent_errors", "Dieter's recent errors",
             "Errors on the live site (pages and tools), newest first: when, where, the kind of error, a code-level "
             "message, and the lines of code it went through. Use it to find why something failed.", recent_errors,
             {"limit": {"type": "integer", "minimum": 1, "maximum": 200}}, read_only=True),
        Tool("studio_health_diagnostic", "Run Studio health diagnostics",
             "Claude Code only: validate the live health system after a deploy. run_all enables and runs all ten "
             "production checks. Call fake_fail twice to prove one incident is reused, then fake_recover to prove "
             "that incident closes. This never sends a phone push or uses real-user canary data.", health_diagnostic,
             {"action": {"type": "string", "enum": ["run_all", "fake_fail", "fake_recover"]}},
             ("action",)),
        Tool("studio_ready_to_merge", "Tell him a change is ready to merge",
             "Claude Code: after a pull request you opened passes its tests, tell Curtis it's ready to merge. It goes "
             "in For you with a push to his phone, and leaves by itself once merged or closed. pull_request: its "
             "number. title: what changes, in his words. what: one or two sentences on what he'll see and how to "
             "check it. minutes: roughly how long he'll need (3 for a change, 10 for a plan to read; whole "
             "number, leave out if unsure).", ready_to_merge,
             {"pull_request": {"type": "integer"}, "title": {"type": "string"}, "what": {"type": "string"},
              "minutes": {"type": "integer"}},
             ("pull_request", "title")),
        Tool("studio_set_regression", "Mark a report as a regression",
             "A regression is a report about something that used to work. New reports are checked automatically; "
             "use this to correct the flag, and when you find what broke it while fixing a report, record the report "
             "and pull request that caused it (and the one that fixed it). Leave a number out to keep it; 0 clears "
             "it. They count on Studio's Now.", set_regression,
             dict(REPORT_ID, regression={"type": "boolean"},
                  caused_by_report={"type": "integer", "description": "The earlier report whose change broke it."},
                  caused_by_pr={"type": "integer", "description": "The pull request that broke it."},
                  fixed_by_pr={"type": "integer", "description": "The pull request that fixed it."},
                  note={"type": "string", "description": "One line on what broke, in plain words."},
                  assistant={"type": "string", "enum": list(ASSISTANTS), "description": "Who is saying: you."}),
             ("report_id", "regression")),
        Tool("studio_set_status", "Update a Studio report",
             "Once the fix is live, check it yourself on the live site (the tools it changed, studio_recent_errors), "
             "then mark it done with a short note: what changed, what you checked, and \"reopen if ...\". Curtis "
             "doesn't do checks (Dec 3, 2026): if part of it can't be checked from here, still mark it done and say "
             "what wasn't verified. in_progress while working on it; open to put it back. Leave status out to "
             "add a note without changing the status.", set_status,
             dict(REPORT_ID, status={"type": "string", "enum": list(STATUSES)}, note={"type": "string"}),
             ("report_id",)),
        Tool("studio_list_conversations", "Ask Dieter conversations",
             "What Curtis asked Ask Dieter inside the site and what Dieter answered, newest first: the page he was on, "
             "and which part of Dieter answered (answered_by: claude = Dieter's chat; anything else is an older "
             "handler, e.g. a shoe log or a run note). Use it when he says Dieter got something wrong.",
             list_conversations,
             {"limit": {"type": "integer", "description": "How many, 1-100 (default 20)."},
              "contains": {"type": "string", "description": "Optional: only exchanges whose question or reply "
                                                            "contains this text."},
              "page": {"type": "string", "description": "Optional: only on pages whose address contains this, "
                                                        "e.g. /apps/trainer."}}, read_only=True),
        Tool("studio_request_change", "Ask Claude Code to build something",
             "Only when Curtis asks you to send a build request or change to Dieter. It goes to Dieter Studio, where "
             "Claude Code (which changes Dieter's code) picks it up, works out where it belongs, asks him if anything "
             "is unclear, and opens a pull request he merges. One request per thing. Describe the outcome he wants "
             "and how he'll check it, in plain words; don't write code. Put any data, examples, tool or table shapes "
             "you need in details.",
             request_change,
             {"title": {"type": "string", "description": "Short, e.g. \"Store ChatGPT images with their source\"."},
              "what": {"type": "string", "description": "What he wants and why, as he'd say it."},
              "done_when": {"type": "string", "description": "How he'll check it works."},
              "details": {"type": "string", "description": "Optional: data, examples, inputs/outputs you need."},
              "area": {"type": "string", "description": "Optional: Kitchen, Assistant, Trainer, Music, Logbook, "
                                                        "Animation, Connector, Build system (Studio, builds, lanes, workers, usage, deploys), or Not sure."},
              "assistant": {"type": "string", "enum": list(ASSISTANTS), "description": "Who is sending: you."},
              "priority": {"type": "string", "enum": list(PRIORITIES), "description": "Optional, if he said: high, "
                                                                                       "normal (default) or low."},
              "after": AFTER,
              "add_to": {"type": "integer", "description": "A duplicate candidate to add this request to."},
              "new_anyway": {"type": "string", "description": "Why this is different from likely matches."},
              "parallel_ok": {"type": "string", "description": "Optional, recorded only: why it can run beside "
                                                               "work in its area. New requests never wait for "
                                                               "their area automatically; use after for a real "
                                                               "prerequisite."},
              "needs_ok": {"type": "array", "items": {"type": "string", "enum": ["money", "delete", "looks"]},
                           "description": "Sensitive effects Curtis must approve before a build starts. Use money "
                                          "only for incremental cost; existing subscriptions and infrastructure "
                                          "need no spending approval."},
              "expense_proposal": {"type": "object", "description": "Required with needs_ok money. A specific "
                                            "incremental expense; missing details cannot authorize spending.",
                                   "properties": {
                                       "purpose": {"type": "string"},
                                       "amount": {"type": "string", "description": "Exact amount or maximum cap."},
                                       "currency": {"type": "string"},
                                       "cadence": {"type": "string", "enum": ["one-time", "recurring"]},
                                       "alternatives": {"type": "string"},
                                       "necessity": {"type": "string"}},
                                   "required": ["purpose", "amount", "currency", "cadence", "alternatives",
                                                "necessity"]}},
             ("title", "what", "done_when", "assistant")),
        Tool("studio_ask", "Ask Curtis a question on a Studio report",
             "When a report needs him to decide something (a plan's open decisions, a choice that changes how a page "
             "looks or what gets saved), ask here instead of listing decisions in a doc or guessing. One question per "
             "call; ask each decision separately. The report shows Waiting on you; it goes to his phone and to "
             "Answer my questions; his answer lands in the report's history (studio_get_report) and the report goes "
             "back to In progress. Give 2-4 short options he can tap when there are clear choices, with the one you "
             "recommend.", ask,
             dict(REPORT_ID,
                  question={"type": "string", "description": "One plain question, readable on a phone."},
                  options={"type": "array", "items": {"type": "string"},
                           "description": "Optional: 2-4 short answers he can tap."},
                  recommended={"type": "string", "description": "Optional: the option you'd pick, word for word."},
                  context={"type": "string", "description": "Optional: one or two sentences he needs to decide."},
                  action_label={"type": "string", "description": "Optional: the one action shown in For you."},
                  destination_url={"type": "string", "description": "Optional Dieter page opened for that action."},
                  assistant={"type": "string", "enum": list(ASSISTANTS), "description": "Who is asking: you."}),
             ("report_id", "question", "assistant")),
        Tool("studio_open_questions", "Questions waiting on Curtis",
             "Every unanswered question on Studio reports, in the order to answer them (report priority, then oldest). "
             "Use it to walk him through them in a chat, one at a time; save each answer with studio_answer.",
             open_questions, {}, read_only=True),
        Tool("studio_answer", "Save his answer to a Studio question",
             "He answered a Studio question in this chat: save his answer, in his words. Only what he said; never "
             "answer for him.", answer,
             {"question_id": {"type": "integer", "description": "From studio_open_questions or studio_get_report."},
              "answer": {"type": "string"},
              "assistant": {"type": "string", "enum": list(ASSISTANTS),
                            "description": "Who is relaying Curtis's words: you."}},
             ("question_id", "answer", "assistant")),
        Tool("studio_review_put", "Create or update a phone review",
             "Create or replace a private Keep/Change review for a Studio report. It returns a destination_url; "
             "attach that URL and a short action_label with studio_ask so Curtis gets one clear phone task. "
             "Each item has a prompt and a JSON-safe proposed value.", put_review,
             dict(REPORT_ID, title={"type": "string"}, items={"type": "array", "items": {"type": "object"}}),
             ("report_id", "title", "items")),
        Tool("studio_review_get", "Read phone review decisions",
             "Read the Keep/Change decisions from a private review set. Apply changed values in the originating "
             "work only after complete is true.", get_review,
             {"review_id": {"type": "integer"}}, ("review_id",), read_only=True),
        Tool("studio_set_priority", "Set a Studio report's priority and order",
             "Priority (high, normal, low) and which reports it goes after. Runs pick high first and never start a "
             "report while one it goes after isn't done. Change it when he asks, or set it when you send a request.",
             set_priority,
             dict(REPORT_ID, priority={"type": "string", "enum": list(PRIORITIES)}, after=AFTER), ("report_id",)),
        Tool("studio_set_codex_slots", "Set how many Codex builds his PC runs at once",
             "Only when he asks: Codex slots per PC, 1 or 2 (Studio Now's switch). A second slot also needs the PC "
             "worker installed with -Slots 2 and a current Codex allowance reading with room. Lowering it only stops "
             "new claims; a running build finishes. Returns the setting and each PC's capacity and idle reasons.",
             set_codex_slots, {"slots": {"type": "integer", "enum": [1, 2]}}, ("slots",)),
        Tool("studio_set_area", "Move a Studio report to another area",
             "Change a report's app area, e.g. Studio, builds, lanes, workers, usage or deploy work to Build system. "
             "Only one build per area runs at a time, so the area decides what it waits for.",
             set_area, dict(REPORT_ID, area={"type": "string", "description": "One of Studio's area names, e.g. "
                                                                              "Build system, Assistant, Kitchen."}),
             ("report_id", "area")),
        Tool("studio_start_now", "Start Claude Code on a report now",
             "Only when he asks to start something now: hands the report to Claude Code right away (Studio's Start "
             "now button) instead of waiting for the twice-a-day run. Claude replies in a conversation in Dieter's "
             "Chat. Works on reports that are New or In progress.", start_now, REPORT_ID, ("report_id",)),
    ])
