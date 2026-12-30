"""Studio tools for Claude and ChatGPT (core/connector): read the problem reports Curtis jots down with "Report a
problem" inside Dieter, mark them done once they're fixed, and pass on a build request he asks an assistant to send.
Admins only, like the Studio pages."""

import json
import os
import re
import time
from datetime import datetime

from core import conversations
from core.chat import lanes
from core.reviews import Invalid as ReviewInvalid
from core.connector.tools import (Tool, ToolError, ToolSet, connector_app, site_url, whole_minutes,
                                  whole_number)
from database import get_current_user_id

from . import merges, routes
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
    for name in ("options", "recommended", "context", "action_label", "destination_url", "steps",
                 "review_links", "recommended_why", "needs_upload"):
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
    return dict(_brief(report), build_stops=routes.store().build_stops(report["id"], get_current_user_id()),
                regression={k: regression[k] for k in ("regression", "caused_by_report",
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
                                               args.get("action_label") or "", args.get("destination_url") or "",
                                               args.get("what_you_need_to_do") or (), args.get("review_links") or (),
                                               args.get("recommended_why") or "", args.get("needs_upload", False)))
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


def set_lane(args):
    _admin()
    report_id = _report(args.get("report_id"))["id"]
    lane = args.get("lane")
    if lane not in REPORT_LANES:
        raise ToolError("Use 'claude_duet' or 'deepseek' to reserve the report or an empty string for normal scheduling.")
    _store_call(lambda: routes.store().set_builder_lane(report_id, lane))
    updated = routes.store().report(report_id)
    return dict(_brief(updated), builder_lane=updated["builder_lane"])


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


def pipeline_status(args):
    _admin()
    return _duet_builds().pipeline_status(get_current_user_id())


def stop_build(args):
    """Keep queued-only stops atomic unless explicitly authorized to stop running work."""
    _admin()
    agent = str(connector_app.get() or "").strip()
    if agent.lower() not in ("claude", "chatgpt", "antigravity", "codex", "codex worker"):
        raise ToolError("Only Claude, ChatGPT, Antigravity or Codex can stop builds through this tool.")
    reason = " ".join(str(args.get("reason") or "").split())
    if not reason:
        raise ToolError("Give a reason for stopping this build.")
    build_id = whole_number(args.get("build_id"), "build_id")
    if args.get("include_running") is True:
        if args.get("authorized") is not True:
            raise ToolError("Set authorized to true only after Curtis explicitly asks to stop this running build.")
        build, message = _duet_builds().stop(build_id, source="studio_stop_build", actor=agent, reason=reason)
    else:
        build, message = _duet_builds().stop_queued(build_id, reason, agent)
    if not build:
        raise ToolError(message)
    return {"stopped": True, "build_id": build["id"], "status": build["status"], "message": message}


def set_codex_slots(args):
    """When he asks: how many Codex builds his PC runs at once (Studio #191)."""
    _admin()
    builds = _duet_builds()
    try:
        builds.set_codex_slots(get_current_user_id(), whole_number(args.get("slots"), "slots"))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return builds.codex_slots_summary(get_current_user_id())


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
    model = str(args.get("model") or "")
    caps = args.get("capabilities") if isinstance(args.get("capabilities"), dict) else {}
    builds = _duet_builds()
    build = builds.runner_claim(provider, worker_id, model, caps)
    if not build and provider and worker_id and builds.provider(get_current_user_id(), provider):
        for report in routes.ready_reports():
            pinned = builds.pinned_lane(report["id"])
            if pinned and pinned != provider:
                continue
            if builds.report_eligible(report["id"]):
                routes.start_report(report["id"])
                build = builds.runner_claim(provider, worker_id, model, caps)
                if build:
                    break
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
    report_id = whole_number(args.get("report_id"), "report_id") if args.get("report_id") is not None else None
    report = _report(report_id) if report_id else None
    if report and report.get("status") not in ("open", "in_progress"):
        return {"claimed": False, "message": f"Report #{report_id} is {report['status_label']} and cannot be claimed."}
    build = _duet_builds().duet_claim(worker_id, model, report_id)
    if not build:
        # The same test the always-on picker uses (report_eligible): a report whose pull request still waits to be
        # decided, or that said it's blocked or has nothing to build, isn't started again just because Duet asked
        # for work (Studio #217: four empty #217 runs on Dec 16).
        if report_id:
            active = _duet_builds()._conn().execute(
                "SELECT builder_lane FROM dieter_chat_builds WHERE user_id=? AND report_id=? "
                "AND status IN ('starting','working') AND updated_at>? ORDER BY id DESC LIMIT 1",
                (get_current_user_id(), report_id, time.time() - 3600)).fetchone()
            if active:
                lane = active["builder_lane"] or "another runner"
                return {"claimed": False, "message": f"Report #{report_id} is already being built by {lane}."}
            lanes_conn = _duet_builds()._lanes_table()
            previous = lanes_conn.execute(
                "SELECT lane,source FROM studio_report_lanes WHERE report_id=?", (report_id,)).fetchone()
            lanes_conn.execute(
                "INSERT INTO studio_report_lanes (report_id,lane,source) VALUES (?,'claude_duet','auto') "
                "ON CONFLICT(report_id) DO UPDATE SET lane='claude_duet',source='auto'", (report_id,))
            _duet_builds().db._commit()
            try:
                routes.start_report(report_id)
            finally:
                if previous:
                    lanes_conn.execute("UPDATE studio_report_lanes SET lane=?,source=? WHERE report_id=?",
                                       (previous["lane"], previous["source"], report_id))
                else:
                    lanes_conn.execute("DELETE FROM studio_report_lanes WHERE report_id=?", (report_id,))
                _duet_builds().db._commit()
        else:
            for ready in routes.ready_reports():
                if ready.get("builder_lane") == "claude_duet" and _duet_builds().report_eligible(ready["id"]):
                    routes.start_report(ready["id"])
                    break
        build = _duet_builds().duet_claim(worker_id, model, report_id)
    return ({"claimed": True, **_duet_packet(build)} if build else
            {"claimed": False, "message": (f"Report #{report_id} is not eligible or conflicts with active work."
                                             if report_id else "No eligible Claude Duet work is ready.")})


def duet_record_review(args):
    _admin()
    report = _report(args.get("report_id"))
    worker_id = str(args.get("worker_id") or "").strip()
    result = " ".join(str(args.get("result") or "").split())
    try:
        started_value = datetime.fromisoformat(str(args.get("started_at") or "").replace("Z", "+00:00"))
        ended_value = datetime.fromisoformat(str(args.get("ended_at") or "").replace("Z", "+00:00"))
        if started_value.utcoffset() is None or ended_value.utcoffset() is None:
            raise ValueError("timezone required")
        started, ended = started_value.timestamp(), ended_value.timestamp()
    except (TypeError, ValueError) as exc:
        raise ToolError("started_at and ended_at must be ISO 8601 times with a timezone.") from exc
    if ended < started:
        raise ToolError("ended_at must be at or after started_at.")
    from core.chat import routes as chat_routes
    chats = chat_routes.store()
    chat = chats.create(f"Studio #{report['id']} review: {result[:120]}")
    build = _duet_builds().record_duet_review(
        chat["id"], report["id"], worker_id, result, started, ended, args.get("model") or "")
    if not build:
        raise ToolError("Give a worker_id and a one-line result.")
    return {"recorded": True, "build_id": build["id"], "report_id": report["id"]}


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


def _recent_ask_threads(db, user_id, *, limit=10, contains="", page=""):
    """Return the signed-in admin's own recent /ask threads with messages and latest timing."""
    conn = db.connect()
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ask_threads'"
    ).fetchone()
    if not has_table:
        return []
    cap = max(1, min(int(limit), 20))
    rows = conn.execute(
        "SELECT id, capability, source_app, source_path, provider, model, title, status, updated_at "
        "FROM ask_threads WHERE user_id=? AND deleted=0 ORDER BY updated_at DESC LIMIT 30",
        (int(user_id),),
    ).fetchall()
    needle = (contains or "").strip().lower()
    page_needle = (page or "").strip().lower()
    threads = []
    for row in rows:
        item = dict(row)
        if page_needle and page_needle not in (item.get("source_path") or "").lower():
            continue
        msgs = [
            {"role": m["role"], "text": (m["text"] or "")[:2000], "created_at": m["created_at"]}
            for m in conn.execute(
                "SELECT role, text, created_at FROM ask_thread_messages "
                "WHERE thread_id=? AND user_id=? ORDER BY id DESC LIMIT 6",
                (item["id"], int(user_id)),
            ).fetchall()
        ]
        msgs.reverse()
        if needle and not any(needle in (m["text"] or "").lower() for m in msgs):
            continue
        timing_row = conn.execute(
            "SELECT route, actual_model, first_token_ms, total_ms, full_render_ms, stage_ms, outcome, reason "
            "FROM ask_turn_log WHERE thread_id=? AND user_id=? ORDER BY id DESC LIMIT 1",
            (item["id"], int(user_id)),
        ).fetchone()
        latest_turn = None
        if timing_row:
            latest_turn = dict(timing_row)
            latest_turn["stage_ms"] = json.loads(latest_turn.get("stage_ms") or "{}")
        threads.append({
            "id": item["id"],
            "source_app": item["source_app"],
            "source_path": item["source_path"],
            "provider": item["provider"],
            "model": item["model"],
            "title": item["title"],
            "updated_at": item["updated_at"],
            "messages": msgs,
            "latest_turn": latest_turn,
        })
        if len(threads) >= cap:
            break
    return threads


def list_conversations(args):
    _admin()
    limit = args.get("limit") or 20
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ToolError("limit is a whole number from 1 to 100.")
    contains = (args.get("contains") or "").strip()
    page = (args.get("page") or "").strip()
    db = routes._state["db"]
    return {
        "conversations": conversations.recent(db, limit=limit, contains=contains, page=page),
        "ask_threads": _recent_ask_threads(db, get_current_user_id(), limit=min(limit, 10),
                                           contains=contains, page=page),
    }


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
    from core.studio_areas import canonical_area

    area = canonical_area(_text(args, "area", 60, required=False))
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
REPORT_LANES = ("", lanes.CLAUDE_DUET, lanes.DEEPSEEK)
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


def recent_ask_turns(args):
    """Operational metadata for Ask Deeter turns; never prompts or answers."""
    _admin()
    from core.chat import routes as chat_routes

    return {"turns": chat_routes.thread_store().recent_turns(args.get("limit") or 30)}


def cloud_costs(args):
    """The same cached, owner-only summary shown on Now; never triggers a paid query."""
    _admin()
    from core.cost_monitor import CostStore
    current = CostStore(routes._state["db"]).view(get_current_user_id())
    snapshot = current.get("snapshot")
    if not snapshot:
        attempt = current.get("latest_attempt") or {}
        return {"status": attempt.get("source_status", "not_configured"),
                "message": attempt.get("message", "No successful cloud cost snapshot is available yet.")}
    allowed = ("source_status", "freshness", "currency", "invoice_month", "gross_cost", "credits", "net_cost",
               "budget", "estimate", "estimate_complete_days", "daily", "services", "query_bytes",
               "observed_through", "collected_at_iso", "data_latency_label")
    return {key: snapshot[key] for key in allowed if key in snapshot}


def lab_status(args):
    _admin()
    if args:
        raise ToolError("Lab status takes no inputs.")
    from core.chat.routes import lab_view
    view = lab_view(get_current_user_id())
    fields = ("id", "recipe", "state", "stage", "progress", "note", "stop_requested", "campaign_id", "scorecard")
    return {"paired": view["paired"], "companion_version": view["companion_version"], "busy": view["busy"],
            "queue": [{k: v for k, v in c.items() if k != "user_id"} for c in view["queued_campaigns"]],
            "campaigns": [{k: v for k, v in c.items() if k != "user_id"} for c in view["campaigns"].values()],
            "runs": [{key: r[key] for key in fields} for r in view["runs"]]}


def _lab_action(action, key):
    def handle(args):
        _admin()
        from core.chat.lab_store import Refused
        from core.chat.routes import lab_control
        allowed = {key, "requested_by", "reason"} if action == "start" else {key}
        if key not in args or set(args) - allowed or not all(isinstance(v, str) for v in args.values()):
            raise ToolError(f"Supply {key} and only supported text fields.")
        try:
            if action == "start":
                return lab_control(get_current_user_id(), action, args[key],
                                   requested_by=args.get("requested_by", "").strip() or "MCP",
                                   reason=args.get("reason", ""))
            result = lab_control(get_current_user_id(), action, args[key])
        except Refused as exc:
            raise ToolError(str(exc)) from None
        return {"run_id" if action == "run" else "campaign_id": result or args[key]}
    return handle


def lab_notebooks_tool(args):
    _admin()
    from core.chat.lab_recipes import RULES
    from core.chat.routes import lab_notebooks
    family = args.get("family")
    if set(args) - {"family"} or (family is not None and family not in RULES):
        raise ToolError("Optional family must be one of: " + ", ".join(RULES))
    store = lab_notebooks()
    owner = get_current_user_id()
    store.ensure_synced(owner, families=[family] if family else None)
    items = [nb for nb in store.list_for_user(owner) if not family or nb["family"] == family]
    return {"notebooks": [
        {
            "project_id": nb["project_id"],
            "family": nb["family"],
            "slug": nb["slug"],
            "title": nb["title"],
            "status": nb["status"],
            "status_label": nb["status_label"],
            "url": nb["url"],
            "updated_when": nb["updated_when"],
            "completed_count": nb["payload"]["completed_count"],
            "failed_count": nb["payload"]["failed_count"],
            "champions": nb["payload"]["champions"],
            "failed_runs": nb["payload"]["failed_runs"],
            "content_markdown": nb["content_markdown"],
        }
        for nb in items
    ]}


def lab_tools():
    from core.chat.lab_recipes import CAMPAIGNS, RECIPES, RULES
    return ToolSet("lab", [
        Tool("lab_status", "Read Lab status", "Paired companion, campaigns, champions and recent numeric scores.",
             lab_status, {}, read_only=True),
        Tool("lab_notebooks", "Read Lab Research Notebooks",
             "Auto-synced scientific Research Notebooks generated from completed and failed Lab campaigns (P18 Calcium, P29 Kiwi).",
             lab_notebooks_tool, {"family": {"type": "string", "enum": list(RULES)}}, read_only=True),
        Tool("lab_start_campaign", "Start a Lab campaign", "Start or join the FIFO queue behind active work. "
             "Returns the existing campaign if already covered. Include your name and reason when possible.",
             _lab_action("start", "campaign_key"),
             {"campaign_key": {"type": "string", "enum": list(CAMPAIGNS)},
              "requested_by": {"type": "string", "maxLength": 80}, "reason": {"type": "string", "maxLength": 500}},
             ("campaign_key",)),
        Tool("lab_stop_campaign", "Stop a Lab campaign", "Cancel a queued campaign. Only stop a running or paused "
             "campaign when Curtis explicitly asks to cancel it. Use lab_start_campaign to join the FIFO queue.",
             _lab_action("stop", "campaign_id"), {"campaign_id": {"type": "string"}}, ("campaign_id",),
             destructive=True),
        Tool("lab_start_run", "Start one Lab run", "Queue one fixed local recipe.",
             _lab_action("run", "recipe_id"), {"recipe_id": {"type": "string", "enum": list(RECIPES)}},
             ("recipe_id",)),
    ])


def tools():
    return ToolSet("studio", [
        Tool("studio_cloud_costs", "Read Google Cloud costs",
             "Read the cached Google Cloud month-to-date actual cost, budget, estimate, daily trend, leading services "
             "and freshness shown on Studio Now. This never refreshes billing or exposes raw billing rows.",
             cloud_costs, {}, read_only=True),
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
             "Claude Duet only: atomically lease the named open report, or the next eligible assigned report, and "
             "return its normal build packet. Retrying returns that worker's active lease.", duet_claim,
             {"worker_id": {"type": "string"}, "model": {"type": "string"},
              "report_id": {"type": "integer"}}, ("worker_id",)),
        Tool("studio_duet_record_review", "Record Claude Duet review work",
             "Record review-only work as a completed Claude Duet timeline bar without starting a code build.",
             duet_record_review,
             {"report_id": {"type": "integer"}, "worker_id": {"type": "string"},
              "model": {"type": "string"}, "started_at": {"type": "string"},
              "ended_at": {"type": "string"}, "result": {"type": "string"}},
             ("report_id", "worker_id", "started_at", "ended_at", "result")),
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
        Tool("studio_recent_ask_turns", "Recent Ask Deeter turns",
             "Metadata-only Ask Deeter turn history: time, surface, selected route and actual model, companion "
             "reachability, first-token and total timing, outcome, and failure reason. It never includes messages.",
             recent_ask_turns, {"limit": {"type": "integer", "minimum": 1, "maximum": 200}}, read_only=True),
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
             "handler, e.g. a shoe log or a run note). Also includes his own recent /ask threads (`ask_threads`) "
             "with messages and latest turn timing. Use it when he says Dieter got something wrong.",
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
              "area": {"type": "string", "description": "Optional: Kitchen, Assistant, Trainer, Academy, Music, Logbook, "
                                                        "Animation, Connector, Build system, or Not sure. Build system "
                                                        "includes Studio, builds, lanes, workers, usage, and deploys."},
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
                  action_label={"type": "string", "description": "For an external task, the completion action shown "
                                      "in For you, such as 'I have signed in'. It records completion; it does not run the task."},
                  destination_url={"type": "string", "description": "Optional Dieter page opened for that action."},
                  what_you_need_to_do={"type": "array", "items": {"type": "string"},
                                           "description": "For an external task, 2-6 numbered plain-English steps: "
                                           "name the device/location, exact command or trustworthy link, and how to verify completion. "
                                           "Also give a completion option and an explicit defer/wait option; never imply a tap runs the task."},
                  review_links={"type": "array", "items": {"type": "object", "properties": {
                      "label": {"type": "string"}, "url": {"type": "string"}}, "required": ["label", "url"]},
                                "description": "Direct PR, document, preview, image, or setup links."},
                  recommended_why={"type": "string", "description": "Why the recommendation is best and what follows."},
                  needs_upload={"type": "boolean", "description": "True when his answer needs a screenshot or image."},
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
        Tool("studio_set_lane", "Assign a Studio report to Claude Duet or DeepSeek or restore normal scheduling",
             "Use 'claude_duet' or 'deepseek' to reserve a report for that worker, or an empty string "
             "to restore normal scheduling. This also moves queued builds and leaves running builds alone.",
             set_lane, dict(REPORT_ID, lane={"type": "string", "enum": list(REPORT_LANES)}),
             ("report_id", "lane")),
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
        Tool("studio_pipeline_status", "Inspect the build pipeline",
             "Read queued and running builds with stale flags, the ten most recent failures and redacted evidence, "
             "runner pauses, machine slots and stuck titles. Times are Unix seconds.", pipeline_status, {},
             read_only=True),
        Tool("studio_stop_build", "Stop a build",
             "Claude, ChatGPT, Antigravity or Codex can stop one queued build. Dieter records the reason and caller. "
             "Only when Curtis explicitly asks to stop this starting or working build, set both include_running "
             "and authorized to true.", stop_build,
             {"build_id": {"type": "integer"}, "reason": {"type": "string"},
              "include_running": {"type": "boolean"}, "authorized": {"type": "boolean"}},
             ("build_id", "reason"), destructive=True),
    ])
