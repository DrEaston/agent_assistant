"""The Assistant's pages and forms: to-dos at a glance, projects (actions, steps, goals, blockers, notes), Reading.

Moved out of api.py. The older Codex project pieces (reviews, research results, plans) and the to-do (scheduler)
forms are still in api.py; move them here when you touch them.
"""

import os
import re
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from core import now as core_now
from core.usage_monitor import InvalidSnapshot, UsageMonitor
from database import get_current_user_id

from . import board, calendar, clock, pages, project_builds, reading, repos

router = APIRouter()
_state = {"db": None, "board": None}


def configure(db):
    _state["db"] = db
    _state["board"] = board.Board(db)
    core_now.register("questions", lambda: board_store().open_questions())
    core_now.register("sessions", lambda: board_store().running_sessions())
    core_now.register("runs", lambda: board_store().last_runs(1))
    core_now.register("away", _away)
    core_now.register("answer", _answer)
    core_now.register("invalid", board.Invalid)


def board_store():
    return _state["board"]


def repo_store():
    return repos.Repos(_state["db"])


def _db():
    return _state["db"]


def usage_monitor():
    from core.notify import routes as notify_routes

    return UsageMonitor(_db(), notifier=notify_routes.store())


def usage_records():
    from core.usage_monitor import UsageRecords

    return UsageRecords(_db())


def usage_records_view(user_id, monitor=None):
    """Allowance and runner records with today's live settings (Studio #216). Never stops the page loading."""
    try:
        from core.chat import routes as chat_routes
        builds = chat_routes.builds()
    except Exception:
        builds = None
    try:
        return usage_records().view(user_id, builds=builds, monitor=monitor)
    except Exception as exc:
        print(f"Warning: the allowance records couldn't load: {type(exc).__name__}")
        return None


def agents_away(user_id, builds=None):
    """Which agents can't read their coordination inbox right now (Studio #220): {role: until} for a pause with a
    known end, {role: True} when nobody knows when. Claude and Codex pause on their plan limits; Codex reads its
    inbox only when a build starts, so with no PC online or every slot busy it can't answer yet. Any reading that
    fails leaves that agent counted as on, which is today's behaviour."""
    if builds is None:
        try:
            from core.chat import routes as chat_routes
            builds = chat_routes.builds()
        except Exception:
            return {}
    away, now = {}, time.time()
    for role, call in (("claude", builds.paused_until), ("codex", builds.codex_paused_until)):
        try:
            until = float(call(user_id) or 0)
        except Exception:
            continue
        if until > now:
            away[role] = until
    if "codex" not in away:
        try:
            if not builds.codex_alive(user_id) or not builds.codex_free_slots(user_id):
                away["codex"] = True
        except Exception:
            pass
    return away


def usage_tick(user_id):
    """Hourly usage and agent-delivery checks that surface on For you and Now."""
    from core.coordination.store import CoordinationStore
    from core.notify import routes as notify_routes

    notifier = notify_routes.store()
    usage_records().check_silent_meters(user_id, notifier)
    coordination = CoordinationStore(_db())
    # Repair alerts created before the acknowledgement hook existed (and any status change made outside the
    # connector). The coordination record is authoritative; an answered message is no longer waiting on Curtis.
    for key in coordination.answered_notification_keys():
        notifier.done(user_id, key)
    for message in coordination.overdue(away=agents_away(user_id)):
        if message["action"] != "notify_curtis":
            continue
        waited = int((time.time() - message["last_delivered_at"]) / 60)
        notifier.post(
            user_id, "studio", f"coord-unanswered:{message['id']}",
            f"Agent message #{message['id']} has no answer",
            url="/apps/issues/now",
            body=(f"{message['owner_role']} and backup {message['backup_role']} did not acknowledge "
                  f"{message['title']} after {waited} minutes and a redelivery."),
            kind="coordination", push=True)


def _usage_view(row):
    item = dict(row)
    def label(value):
        stamp = datetime.fromtimestamp(value, clock.zone())
        return f"{stamp.strftime('%a, %b')} {stamp.day}, {stamp.strftime('%I:%M %p').lstrip('0')}"
    item["observed_label"] = label(item["observed_at"])
    source = (item.get("payload") or {}).get("source_kind", "")
    item["source_label"] = {"codex_session_log": "Automatic (Codex session log)",
                            "claude_statusline": "Automatic (Claude Code status line)",
                            "connector_agent": "Reported by connected agent"}.get(source, "Manual reading")
    minutes = int(item.get("age_seconds") or 0) // 60
    item["age_label"] = ("just now" if minutes < 1 else f"{minutes} min ago" if minutes < 120
                         else f"{minutes // 60} h ago" if minutes < 2880 else f"{minutes // 1440} days ago")
    item["reset_label"] = (label(item["reset_at"])
                           if item.get("reset_at") else "")
    item["weekly_reset_label"] = (label(item["weekly_reset_at"])
                                  if item.get("weekly_reset_at") else "")
    seconds = item.get("reset_seconds")
    if seconds is not None:
        minutes = int(seconds) // 60
        if minutes < 60:
            item["reset_countdown"] = f"in {minutes} min"
        elif minutes < 48 * 60:
            item["reset_countdown"] = f"in {minutes // 60} h {minutes % 60} min"
        else:
            item["reset_countdown"] = f"in {minutes // 1440} days {minutes % 1440 // 60} h"
    if item.get("pace"):
        difference = item["pace"]["difference"]
        item["pace_label"] = (f"{abs(difference):.0f} points under elapsed pace" if difference < -0.5
                              else f"{difference:.0f} points ahead of pace" if difference > 0.5
                              else "On elapsed pace")
    if item.get("projection"):
        item["projection_label"] = label(item["projection"]["exhaustion_at"])
    return item


def dict_from_row(row):
    return dict(row) if row is not None else None


def dicts_from_rows(rows):
    return [dict(r) for r in rows]


def safe_redirect_path(path, fallback="/"):
    """Keep form redirects inside this app."""
    return path if path and path.startswith("/") and not path.startswith("//") else fallback


@router.get("/apps/assistant")
def assistant_app(request: Request):
    """The Assistant: to-dos (with dates), projects and reading at a glance (apps/assistant/pages.py)."""
    return _assistant_home(request)


def _assistant_home(request, conflict=None):
    items = [pages.todo_view(dict(r)) for r in _db().get_scheduler_items(status="open", limit=100)]
    done = [pages.todo_view(dict(r)) for r in _db().get_recent_completed_scheduler_items(limit=8)]
    books = reading.ReadingStore(_db()).books()
    counts = {s: sum(1 for b in books if b["status"] == s) for s in reading.STATUSES}
    from core.executive import store as executive_store
    return pages.home_page(todos=items, done=done, projects=assistant_project_rows(), reading=counts,
                           calendar=calendar.Store(_db()).status(get_current_user_id()),
                           calendar_message=request.query_params.get("calendar", ""),
                           conflict=conflict,
                           decision_count=executive_store.count(_db()))


@router.post("/scheduler/create")
def create_scheduler_item(request: Request, title: str = Form(...), scheduled_for: str = Form(""), start_time: str = Form(""),
                          duration: int = Form(60), notes: str = Form(""), allow_conflict: bool = Form(False),
                          ):
    """Create an untimed to-do or an explicit Phoenix time block."""
    starts_at = ends_at = ""
    if start_time:
        if not scheduled_for or duration not in (15, 30, 45, 60, 90, 120):
            raise HTTPException(status_code=400, detail="Choose a date and duration for the time block.")
        try:
            start = datetime.fromisoformat(f"{scheduled_for}T{start_time}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Choose a valid start time.") from exc
        starts_at = start.isoformat(timespec="minutes")
        ends_at = (start + timedelta(minutes=duration)).isoformat(timespec="minutes")
        if not allow_conflict and calendar.Sync(_db()).conflicts(starts_at, ends_at, get_current_user_id()):
            return _assistant_home(request, conflict={"title": title.strip(), "scheduled_for": scheduled_for,
                                   "start_time": start_time, "duration": duration, "notes": notes})
    item_id = _db().add_scheduler_item(title.strip(), scheduled_for=scheduled_for, notes=notes, source="manual",
                                       starts_at=starts_at, ends_at=ends_at, time_zone="America/Phoenix")
    calendar.Sync(_db()).sync(dict(_db().get_scheduler_item(item_id)), get_current_user_id())
    return RedirectResponse(url="/apps/assistant", status_code=303)


def _calendar_config(request):
    return {"client_id": os.getenv("DIETER_GOOGLE_CALENDAR_CLIENT_ID", ""),
            "client_secret": os.getenv("DIETER_GOOGLE_CALENDAR_CLIENT_SECRET", ""),
            "state_secret": os.getenv("SECRET_KEY", "dieter-local-secret"),
            "redirect_uri": str(request.url_for("google_calendar_callback"))}


@router.get("/apps/assistant/google-calendar/connect")
def google_calendar_connect(request: Request):
    from database import get_current_user_id
    config = _calendar_config(request)
    if not config["client_id"] or not config["client_secret"] or not os.getenv("DIETER_GOOGLE_CALENDAR_KEY"):
        raise HTTPException(status_code=503, detail="Google Calendar is not configured yet.")
    state = calendar.oauth_state(get_current_user_id(), config["state_secret"])
    return RedirectResponse(calendar.authorization_url(config["client_id"], config["redirect_uri"], state), status_code=303)


@router.get("/apps/assistant/google-calendar/callback", name="google_calendar_callback")
def google_calendar_callback(request: Request, code: str = "", state: str = ""):
    from database import get_current_user_id
    user_id, config = get_current_user_id(), _calendar_config(request)
    if not calendar.check_oauth_state(state, user_id, config["state_secret"]):
        raise HTTPException(status_code=400, detail="This Calendar sign-in expired. Start again from To-dos.")
    client = calendar.GoogleClient()
    tokens = client.exchange(code, config["redirect_uri"], config["client_id"], config["client_secret"])
    if not tokens.get("refresh_token") or not tokens.get("access_token"):
        raise HTTPException(status_code=400, detail="Google did not return an offline connection. Try connecting again.")
    made = client.create_calendar(tokens["access_token"])
    if not made.get("id"):
        raise HTTPException(status_code=502, detail="Google did not create the Dieter calendar.")
    calendar.Store(_db()).save(user_id, tokens["refresh_token"], tokens.get("scope", "").split() or calendar.SCOPES, made["id"])
    return RedirectResponse(url="/apps/assistant?calendar=connected", status_code=303)


@router.post("/apps/assistant/google-calendar/disconnect")
def google_calendar_disconnect():
    from database import get_current_user_id
    calendar.Store(_db()).disconnect(get_current_user_id())
    return RedirectResponse(url="/apps/assistant?calendar=disconnected", status_code=303)


def assistant_project_rows():
    rows = []
    for project in dicts_from_rows(_db().get_all_projects()):
        open_actions = dicts_from_rows(_db().get_open_recommended_actions(project["id"]))
        rows.append({"id": project["id"], "name": project["name"], "open": len(open_actions),
                     "next": open_actions[0]["action"] if open_actions else "",
                     "about": (project.get("description") or "").strip().splitlines()[0][:140]
                     if (project.get("description") or "").strip() else ""})
    return rows


@router.get("/apps/assistant/board")
def assistant_board(request: Request, kitchen: int = 0):
    """The work board (docs/work_board_plan.md): a panel per project, who it waits on, what Claude did lately.
    ?kitchen=1: the kitchen screen (big type, no dock, refreshes every 5 minutes)."""
    from datetime import datetime

    from core.notify import routes as notify_routes

    try:
        waiting = notify_routes.for_you(request)
    except Exception as exc:
        print(f"Warning: the board couldn't load For you: {exc!r}")
        waiting = []
    now = datetime.now()
    panels = board_store().panels()
    try:
        from core.chat import routes as chat_routes
        from database import get_current_user_id

        working = {b["project_id"]: f"/chat/{b['chat_id']}" for b in chat_routes.builds().running(get_current_user_id())
                   if b.get("project_id")}
    except Exception as exc:
        print(f"Warning: the board couldn't load running builds: {exc!r}")
        working = {}
    for p in panels:
        p["build_url"] = working.get(p["id"], "")
    return pages.render("assistant_board.html", panels=panels, for_you=waiting,
                        runs=board_store().last_runs(), kitchen=bool(kitchen), current="/apps/assistant/board",
                        now_label=f"{now.strftime('%A')} {now.strftime('%I:%M %p').lstrip('0')}",
                        page_url="/apps/assistant/board")


def _away():
    return [{"id": p["id"], "name": p["name"], "next": p["next"], "lives_label": p["lives_label"]}
            for p in board_store().panels() if p["away"] and p["next"] and p["waiting_on"] != "you"]


def _answer(store, project_id, answer):
    board_store().answer(store, project_id, answer, start=project_builds.start_after_answer)


@router.api_route("/apps/assistant/now", methods=["GET"])
@router.api_route("/apps/assistant/now/{rest:path}", methods=["GET", "POST"])
def assistant_now_moved(rest: str = ""):
    """Now moved to Studio (Studio #75): old bookmarks, pushes and forms land there (307 keeps a form's POST)."""
    return RedirectResponse(url="/apps/issues/now" + (f"/{rest}" if rest else ""), status_code=307)


@router.get("/apps/assistant/projects")
def assistant_projects_page(request: Request):
    return pages.projects_page(projects=assistant_project_rows())


@router.get("/apps/assistant/reading")
def assistant_reading_page(request: Request, show: str = ""):
    store = reading.ReadingStore(_db())
    return pages.reading_page(books=store.books(), show=show if show in reading.STATUSES else "",
                              suggestions=store.suggestions())


def _claude_code_notice(monitor, user_id):
    """The Claude Code reading's age, or plainly why it is not current (Studio #213)."""
    status = monitor.claude_code_status(user_id)
    if status["fresh"]:
        minutes = int(status["age_seconds"]) // 60
        age = "just now" if minutes < 1 else f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"
        return {"fresh": True, "text": f"Claude Code reading is current (read {age})."}
    return {"fresh": False, "text": f"Claude Code reading is not current. {status['reason']}"}


@router.get("/apps/assistant/usage")
def assistant_usage_page(request: Request):
    monitor = usage_monitor()
    user_id = get_current_user_id()
    groups = []
    missing = []
    for provider, label in (("anthropic", "Claude plan"), ("openai", "Codex")):
        readings = [row for row in monitor.current(user_id, provider)
                    if row["freshness"] == "current" and row["product"] != "claude_duet"]
        if provider == "anthropic":
            # Claude sources consume the same plan. A source may report both, so keep only the
            # newest reading for each shared plan window instead of showing two apparent allowances.
            shared = {}
            other = []
            for row in readings:
                if row["product"] in {"claude_chat", "claude_code"} and row["usage_kind"] == "allowance":
                    key = (row["usage_kind"], row["period_kind"])
                    if key not in shared or row["observed_at"] > shared[key]["observed_at"]:
                        shared[key] = row
                else:
                    other.append(row)
            readings = list(shared.values()) + other
        if readings:
            groups.append({"label": label, "readings": [_usage_view(row) for row in readings]})
        else:
            missing.append(label)

    duet = [row for row in monitor.current(user_id, "anthropic")
            if row["freshness"] == "current" and row["product"] == "claude_duet"]
    if duet:
        now = datetime.now(clock.zone()).timestamp()
        for row in duet:
            weekly_reset = row.get("weekly_reset_at") or clock.next_weekday_timestamp(1, "13:00")
            while weekly_reset <= now:
                weekly_reset += 7 * 86400
            row["weekly_reset_at"] = weekly_reset
        groups.append({"label": "Claude Duet credit", "readings": [_usage_view(row) for row in duet]})
    else:
        missing.append("Claude Duet credit")
    return pages.usage_page(providers=groups, capabilities={}, missing=missing,
                            claude_code=_claude_code_notice(monitor, user_id),
                            records=usage_records_view(user_id, monitor))


# The one number he usually knows (Studio #112): "% used this week", as the providers show it (Dec 9: he typed what
# he'd used into a "% left" box), saved as what's left. The reset is a weekday and a time, his time. Claude's is the
# reading Claude's weekly pacing reads (core/chat/builds.py claude_on_weekly_pace); the pool labels match the
# PC collector's (scripts/collect_ai_usage.py), so a typed reading and an automatic one land on the same card.
QUICK_READINGS = {
    "anthropic": {"label": "Claude", "product": "claude_code", "product_pool": "Claude plan",
                  "reset": (1, "13:00"),  # Tuesday 1:00 pm
                  "hint": "From Claude's Usage screen or Claude Code /usage: the weekly limit."},
    "openai": {"label": "Codex", "product": "shared_agent_pool", "product_pool": "Codex shared pool",
               "reset": None,
               "hint": "From Codex /status: the weekly limit. If it shows what's left, take that from 100."},
}


def _quick_reset(monitor, user_id, provider):
    """The weekday and time the quick form starts on: his last one (or an automatic reading's), else the default.

    "manual_web" readings are skipped: before Dec 9 their typed times were saved in the wrong time zone."""
    quick = QUICK_READINGS[provider]
    for row in monitor.store.history(user_id, provider, quick["product_pool"], "weekly", limit=100):
        if (row["product"] == quick["product"] and row["reset_at"]
                and (row.get("payload") or {}).get("source_kind") != "manual_web"):
            at = datetime.fromtimestamp(row["reset_at"], clock.zone())
            return {"reset_day": at.weekday(), "reset_time": at.strftime("%H:%M")}
    day, at = quick["reset"] or ("", "")
    return {"reset_day": day, "reset_time": at}


@router.post("/apps/assistant/usage/quick")
def assistant_usage_quick(provider: str = Form(...), used_percent: str = Form(...), reset_day: str = Form(""),
                          reset_time: str = Form("")):
    quick = QUICK_READINGS.get(provider)
    if not quick:
        raise HTTPException(status_code=400, detail="Choose Claude or Codex.")
    try:
        used = float(used_percent)
        if not 0 <= used <= 100:
            raise ValueError("The percentage used must be between 0 and 100.")
        if reset_day and not reset_time:
            raise ValueError("Add the time it resets, or choose \"Not sure\" for the day.")
        reset = clock.next_weekday_timestamp(reset_day, reset_time) if reset_day else None
        usage_monitor().record_snapshot(get_current_user_id(), {
            "provider": provider, "source_kind": "manual_quick", "product": quick["product"],
            "usage_kind": "allowance", "product_pool": quick["product_pool"], "period_kind": "weekly",
            "remaining_percent": round(100 - used, 4), "reset_at": reset, "availability": "current",
        })
    except (InvalidSnapshot, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/usage", status_code=303)


@router.post("/apps/assistant/usage/snapshot")
def assistant_usage_snapshot(provider: str = Form("openai"), product: str = Form("shared_agent_pool"),
                             usage_kind: str = Form(""), period_kind: str = Form(...), product_pool: str = Form(...),
                             remaining_percent: str = Form(""), reset_at: str = Form(""),
                             credit_balance: str = Form(""), credit_unit: str = Form("credits"),
                             spend_amount: str = Form(""), currency: str = Form("USD"),
                             availability: str = Form("current"), unavailable_reason: str = Form("")):
    try:
        reset = clock.typed_timestamp(reset_at) if reset_at else None
        usage_monitor().record_snapshot(get_current_user_id(), {
            "provider": provider, "source_kind": "manual_web", "product": product,
            "usage_kind": usage_kind or ("purchased_credits" if period_kind == "credits" else "allowance"),
            "product_pool": product_pool,
            "period_kind": period_kind, "remaining_percent": remaining_percent or None,
            "reset_at": reset, "credit_balance": credit_balance or None,
            "credit_unit": credit_unit if period_kind == "credits" and credit_balance else None,
            "spend_amount": spend_amount or None, "currency": currency if spend_amount else None,
            "availability": availability, "unavailable_reason": unavailable_reason,
        })
    except (InvalidSnapshot, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/usage", status_code=303)


@router.post("/apps/assistant/usage/warnings")
def assistant_usage_warnings(period_kind: str = Form(...), threshold_50: str = Form(""),
                             threshold_25: str = Form(""), threshold_10: str = Form(""),
                             provider: str = Form("openai"), product: str = Form("shared_agent_pool"),
                             product_pool: str = Form("*")):
    usage_monitor().configure_warnings(get_current_user_id(), provider, period_kind,
                                       {50: bool(threshold_50), 25: bool(threshold_25), 10: bool(threshold_10)},
                                       product=product, product_pool=product_pool)
    return RedirectResponse(url="/apps/assistant/usage", status_code=303)


@router.post("/api/usage/snapshots")
async def usage_snapshot_api(request: Request):
    """Accept one normalized, manually copied reading from the optional PC helper."""
    from fastapi.responses import JSONResponse
    from database import reset_current_user_id, set_current_user_id

    auth = request.headers.get("authorization", "")
    token_value = auth[7:] if auth.lower().startswith("bearer ") else ""
    user_id, error = repo_store().authorize_request(token_value, "usage_snapshot")
    if error == "rate_limited":
        return JSONResponse({"error": "Wait a moment before sending another reading."}, status_code=429,
                            headers={"Retry-After": "2"})
    if not user_id:
        return JSONResponse({"error": "Not allowed."}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Send JSON."}, status_code=400)
    user_token = set_current_user_id(user_id)
    try:
        if isinstance(body, dict) and body.get("refresh_failed"):
            usage_monitor().record_refresh_failure(user_id, body.get("provider"), body.get("source_kind"),
                                                   body.get("reason"))
            return {"saved": False, "recorded_failure": True}
        reading = usage_monitor().record_snapshot(user_id, body)
        return {"saved": True, "snapshot_id": reading["id"], "freshness": reading["freshness"]}
    except InvalidSnapshot as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        reset_current_user_id(user_token)


@router.post("/apps/assistant/reading/suggestions/{suggestion_id}")
def assistant_reading_decide(suggestion_id: int, decision: str = Form(...)):
    """Keep (onto the shelf, ★ with keep_star) or skip (not for me) a suggestion from Claude, ChatGPT or Dieter."""
    try:
        reading.ReadingStore(_db()).decide(suggestion_id, decision in ("keep", "keep_star"), decision == "keep_star")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/reading", status_code=303)


@router.post("/apps/assistant/reading/{book_id}/rate")
def assistant_reading_rate(book_id: int, rating: str = Form(""), thoughts: str = Form("")):
    try:
        reading.ReadingStore(_db()).update(book_id, rating=rating or 0, thoughts=thoughts)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/reading?show=read", status_code=303)


@router.get("/apps/assistant/reading/bookstore")
def assistant_bookstore_page(request: Request):
    return pages.bookstore_page(checklist=reading.ReadingStore(_db()).checklist())


@router.post("/apps/assistant/reading/add")
def assistant_reading_add(title: str = Form(...), author: str = Form(""), high_priority: str = Form("")):
    try:
        reading.ReadingStore(_db()).add(title, author, bool(high_priority))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/reading", status_code=303)


@router.post("/apps/assistant/reading/{book_id}/status")
def assistant_reading_status(book_id: int, status: str = Form(...), next: str = Form("/apps/assistant/reading")):
    try:
        reading.ReadingStore(_db()).update(book_id, status=status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=safe_redirect_path(next, "/apps/assistant/reading"), status_code=303)


@router.post("/apps/assistant/reading/{book_id}/delete")
def assistant_reading_delete(book_id: int):
    reading.ReadingStore(_db()).delete(book_id)
    return RedirectResponse(url="/apps/assistant/reading", status_code=303)


@router.post("/apps/assistant/reading/bookstore/shelf")
def assistant_bookstore_shelf(key: str = Form(...), checked: str = Form("")):
    reading.ReadingStore(_db()).check_shelf(key, bool(checked))
    return RedirectResponse(url="/apps/assistant/reading/bookstore", status_code=303)


@router.post("/apps/assistant/reading/bookstore/done")
def assistant_bookstore_done():
    reading.ReadingStore(_db()).finish_visit()
    return RedirectResponse(url="/apps/assistant/reading", status_code=303)


@router.post("/apps/assistant/feedback")
def assistant_feedback(request: Request, text: str = Form(...), page: str = Form("/apps/assistant")):
    """The Assistant pages' "Report a problem" box: a Studio report."""
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Describe the problem.")
    user = getattr(request.state, "current_user", None) or {}
    _db().add_app_feedback_report(title=f"[Assistant] {text.splitlines()[0][:80]}", area="Assistant", page_url=page[:300],
                               page_title="Assistant", reporter_name=user.get("name", "") or "",
                               reporter_email=user.get("email", "") or "", raw_feedback=text[:4000])
    return RedirectResponse(url=safe_redirect_path(page, "/apps/assistant") , status_code=303)


@router.get("/apps/assistant/planner")
def assistant_planner_app(request: Request):
    """The old planner page: the Assistant's home now."""
    return RedirectResponse(url="/apps/assistant", status_code=303)


@router.get("/apps/assistant/scheduler")
def assistant_scheduler_app(request: Request):
    """The old scheduler page: to-dos are the Assistant's home now."""
    return RedirectResponse(url="/apps/assistant", status_code=303)


@router.get("/projects/{project_id}")
def project_detail(request: Request, project_id: int):
    """A project in the Assistant: next actions (with steps), goals, blockers, notes (apps/assistant/pages.py)."""
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    actions = []
    for action in dicts_from_rows(_db().get_recommended_actions(project_id)):
        steps = dicts_from_rows(_db().get_task_steps(action["id"]))
        actions.append(dict(action, done=action.get("status") == "done", steps_total=len(steps),
                            steps_done=sum(1 for s in steps if s.get("status") == "done")))
    notes = [dict(n, when=str(n.get("created_at") or "")[:10]) for n in dicts_from_rows(_db().get_notes(project_id))]
    todos = [pages.todo_view(dict(r)) for r in _db().get_scheduler_items(status="open", limit=100)
             if dict(r).get("project_id") == project_id]
    lives_in = repo_store().lives_in(project_id)
    from core import project_prompts

    return pages.project_page(project=project, actions=actions, goals=dicts_from_rows(_db().get_weekly_goals(project_id)),
                              blockers=dicts_from_rows(_db().get_blockers(project_id)), notes=notes, todos=todos,
                              home={"lives_in": lives_in, "label": repos.label_for(lives_in)},
                              activity=repo_store().last_activity(project_id) if lives_in != repos.HOME else None,
                              prompt=project_prompts.for_project(_db(), project))


@router.post("/projects/{project_id}/lives-in")
def project_lives_in(project_id: int, lives_in: str = Form("")):
    """Where this project's work lives: dieter, local:<repo> or github:<owner>/<repo> (Studio #70)."""
    try:
        repo_store().set_lives_in(project_id, lives_in)
    except repos.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.get("/apps/assistant/repos")
def repos_page(request: Request):
    """Device tokens for the git hooks on his PC (scripts/track_repo.ps1 and .sh)."""
    return pages.repos_page(tokens=repo_store().tokens())


@router.post("/apps/assistant/repos/token")
def repos_create_token(label: str = Form("")):
    """A new device token, shown once on the page that answers (only its hash is kept)."""
    store = repo_store()
    token = store.create_token(label)
    return pages.repos_page(tokens=store.tokens(), new_token=token)


@router.post("/apps/assistant/repos/token/{token_id}/revoke")
def repos_revoke_token(token_id: int):
    repo_store().revoke_token(token_id)
    return RedirectResponse(url="/apps/assistant/repos", status_code=303)


@router.post("/api/projects/activity")
async def projects_activity(request: Request):
    """A git hook on his PC says what happened in a repo (subjects, branch, number of files; nothing else). Signed in
    with a device token (Bearer), not a cookie: api.py lets /api/projects/activity through to here."""
    from fastapi.responses import JSONResponse

    from database import reset_current_user_id, set_current_user_id

    auth = request.headers.get("authorization", "")
    store = repo_store()
    user = store.user_for_token(auth[7:] if auth.lower().startswith("bearer ") else "")
    if not user:
        return JSONResponse({"error": "Not allowed."}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Send JSON."}, status_code=400)
    token = set_current_user_id(user)
    try:
        return store.record(body)
    except repos.Invalid as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        reset_current_user_id(token)


@router.post("/projects/{project_id}/update")
def update_project_form(
    project_id: int,
    name: str = Form(...),
    description: str = Form(""),
    priority_score: int = Form(3),
):
    """Update the project identity and brief from its detail page."""
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    clean_name = re.sub(r"\s+", " ", (name or "").strip())
    if not clean_name:
        raise HTTPException(status_code=400, detail="Project name is required")
    _db().update_project_details(
        project_id,
        name=clean_name[:80],
        description=(description or "").strip(),
        priority_score=max(1, min(5, priority_score)),
    )
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.get("/projects/{project_id}/actions/{action_id}")
def action_detail(request: Request, project_id: int, action_id: int):
    """A project action and its steps (apps/assistant/pages.py)."""
    project = dict_from_row(_db().get_project_by_id(project_id))
    action = dict_from_row(_db().get_recommended_action(action_id))
    if not project or not action or action["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Task not found")
    steps = [dict(s, done=s.get("status") == "done") for s in dicts_from_rows(_db().get_task_steps(action_id))]
    return pages.action_page(project=project, action=dict(action, done=action.get("status") == "done"), steps=steps)


@router.post("/projects/{project_id}/notes/add")
@router.post("/projects/{project_id}/notes/create")
def add_note_form(project_id: int, content: str = Form(...)):
    """Add note via form."""
    _db().add_note(project_id, content)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/actions/add")
@router.post("/projects/{project_id}/actions/create")
def add_action_form(project_id: int, title: str = Form(None), action: str = Form(None), priority: str = Form(...)):
    """Add action via form."""
    _db().add_recommended_action(project_id, title or action, priority)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/actions/{action_id}/complete")
def complete_action_form(project_id: int, action_id: int):
    """Mark action complete via form."""
    _db().mark_recommended_action_complete(action_id)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/actions/{action_id}/steps/create")
def add_task_step_form(project_id: int, action_id: int, step: str = Form(...)):
    """Add a checklist step to a task."""
    _db().add_task_step(action_id, step)
    return RedirectResponse(url=f"/projects/{project_id}/actions/{action_id}", status_code=303)


@router.post("/projects/{project_id}/actions/{action_id}/steps/{step_id}/complete")
def complete_task_step_form(project_id: int, action_id: int, step_id: int):
    """Mark a task checklist step complete."""
    _db().mark_task_step_complete(step_id)
    return RedirectResponse(url=f"/projects/{project_id}/actions/{action_id}", status_code=303)


@router.post("/projects/{project_id}/actions/{action_id}/steps/{step_id}/reopen")
def reopen_task_step_form(project_id: int, action_id: int, step_id: int):
    """Reopen a completed task checklist step."""
    _db().reopen_task_step(step_id)
    return RedirectResponse(url=f"/projects/{project_id}/actions/{action_id}", status_code=303)


@router.post("/projects/{project_id}/blockers/add")
@router.post("/projects/{project_id}/blockers/create")
def add_blocker_form(project_id: int, description: str = Form(...), severity: str = Form(...)):
    """Add blocker via form."""
    _db().add_blocker(project_id, description, severity)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/goals/add")
@router.post("/projects/{project_id}/goals/create")
def add_goal_form(project_id: int, title: str = Form(None), goal: str = Form(None), target_completion: str = Form("")):
    """Add goal via form."""
    _db().add_weekly_goal(project_id, title or goal)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/goals/{goal_id}/complete")
def complete_goal_form(project_id: int, goal_id: int):
    """Mark goal as complete via form."""
    _db().mark_goal_complete(goal_id)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/blockers/{blocker_id}/delete")
def delete_blocker_form(project_id: int, blocker_id: int):
    """Delete blocker via form."""
    _db().delete_blocker(blocker_id)
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)
