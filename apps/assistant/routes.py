"""The Assistant's pages and forms: to-dos at a glance, projects (actions, steps, goals, blockers, notes), Reading.

Moved out of api.py. The older Codex project pieces (reviews, research results, plans) and the to-do (scheduler)
forms are still in api.py; move them here when you touch them.
"""

import os
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import board, calendar, pages, project_builds, reading, repos

router = APIRouter()
_state = {"db": None, "board": None}


def configure(db):
    _state["db"] = db
    _state["board"] = board.Board(db)


def board_store():
    return _state["board"]


def repo_store():
    return repos.Repos(_state["db"])


def _db():
    return _state["db"]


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
    items = [pages.todo_view(dict(r)) for r in _db().get_scheduler_items(status="open", limit=100)]
    done = [pages.todo_view(dict(r)) for r in _db().get_recent_completed_scheduler_items(limit=8)]
    books = reading.ReadingStore(_db()).books()
    counts = {s: sum(1 for b in books if b["status"] == s) for s in reading.STATUSES}
    from database import get_current_user_id
    return pages.home_page(todos=items, done=done, projects=assistant_project_rows(), reading=counts,
                           calendar=calendar.Store(_db()).status(get_current_user_id()),
                           calendar_message=request.query_params.get("calendar", ""))


@router.post("/scheduler/create")
def create_scheduler_item(title: str = Form(...), scheduled_for: str = Form(""), start_time: str = Form(""),
                          duration: int = Form(60), notes: str = Form("")):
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
    _db().add_scheduler_item(title.strip(), scheduled_for=scheduled_for, notes=notes, source="manual",
                             starts_at=starts_at, ends_at=ends_at, time_zone="America/Phoenix")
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
    try:
        now_top = now_list(request)
    except Exception as exc:
        print(f"Warning: the board couldn't load the Now list: {exc!r}")
        now_top = None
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
    return pages.render("assistant_board.html", panels=panels, for_you=waiting, now_top=now_top,
                        runs=board_store().last_runs(), kitchen=bool(kitchen), current="/apps/assistant/board",
                        now_label=f"{now.strftime('%A')} {now.strftime('%I:%M %p').lstrip('0')}",
                        page_url="/apps/assistant/board")


def now_list(request):
    """The Now screen's list (apps/assistant/now.py), for the page, the Board's top and the data address."""
    from core.notify import routes as notify_routes
    from database import get_current_user_id

    return _now_for(get_current_user_id(), bool(notify_routes._state["is_admin"](request)), lambda: notify_routes.for_you(request))


def _now_for(user, admin, for_you):
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes
    from core.notify.store import startables

    from . import now

    parts = {}
    for name, fn in (("builds", lambda: chat_routes.builds().running(user)),
                     ("for_you", for_you),
                     ("questions", lambda: board_store().open_questions()),
                     ("startables", lambda: startables(user, admin)),
                     ("sessions", lambda: board_store().running_sessions()),
                     ("runs", lambda: board_store().last_runs(1)),
                     ("pulls", chat_builds.open_pull_requests),
                     ("away", lambda: [{"id": p["id"], "name": p["name"], "next": p["next"], "lives_label": p["lives_label"]}
                                       for p in board_store().panels() if p["away"] and p["next"] and p["waiting_on"] != "you"])):
        try:
            parts[name] = fn()
        except Exception as exc:  # one part's trouble never hides the rest
            print(f"Warning: the Now screen couldn't load {name}: {exc!r}")
            parts[name] = []
    return now.build_now(**parts)


def tick(user_id):
    """The hourly clock: his daily push, "3 things need you, about 10 min" (docs/now_screen_plan.md, step 4)."""
    import time

    from core.notify import push as push_module
    from core.notify import routes as notify_routes

    from . import now

    if not push_module.available() or not now.due_slot(time.time(), push_module.ZONE):
        return
    user = _db().get_user_by_id(user_id)
    admin = bool(user and user["role"] == "admin" and user["status"] == "active")
    data = _now_for(user_id, admin, lambda: notify_routes.store().for_you(user_id, admin=admin))
    now.push_digest(notify_routes.push(), user_id, data, time.time(), push_module.ZONE)


@router.get("/apps/assistant/now")
def assistant_now(request: Request):
    from core.chat import builds as chat_builds
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    if not chat_builds.ready():
        chat_routes.sweep_chain(get_current_user_id())  # a merged step starts the next one
    user = get_current_user_id()
    builds = chat_routes.builds()
    return pages.render("assistant_now.html", title="Now", now=now_list(request), builds_ready=not chat_builds.ready(),
                        always_on=builds.always_on(user), stuck=builds.stuck(user),
                        current="/apps/assistant/now", page_url="/apps/assistant/now")


@router.post("/apps/assistant/now/keep-working")
def assistant_keep_working(on: str = Form("")):
    """The "Keep Claude working" switch (Studio #69). Switching it on starts the next ready thing at once."""
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    user = get_current_user_id()
    chat_routes.builds().set_setting(user, "keep_working", "1" if on == "1" else "0")
    if on == "1":
        chat_routes.sweep_idle(user)
    return RedirectResponse(url="/apps/assistant/now", status_code=303)


@router.post("/apps/assistant/now/codex-handoff")
def assistant_codex_handoff(build_id: int = Form(0)):
    """Claude's out: one tap pauses it and queues what it couldn't finish for Codex (or one build, given its ID)."""
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    try:
        if build_id:
            chat_routes.builds().handoff_after_limit(get_current_user_id(), build_id)
        else:
            chat_routes.builds().handoff_all(get_current_user_id())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/now", status_code=303)


@router.post("/apps/assistant/now/unstick")
def assistant_unstick():
    """Claude was out: its fast failures stop counting, so Always on picks those things up again."""
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    chat_routes.builds().forgive_quick_failures(get_current_user_id())
    return RedirectResponse(url="/apps/assistant/now", status_code=303)


@router.post("/apps/assistant/now/credits-reminder")
def assistant_credits_reminder():
    """He has turned usage credits off (or doesn't want the reminder): hide it."""
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    chat_routes.builds().set_setting(get_current_user_id(), "credits_reminder", "dismissed")
    return RedirectResponse(url="/apps/assistant/now", status_code=303)


@router.get("/apps/assistant/now/api")
def assistant_now_api(request: Request):
    return now_list(request)


@router.post("/apps/assistant/now/answer")
def assistant_now_answer(project_id: int = Form(...), answer: str = Form("")):
    """Answer a project's question from the Now screen (the same path as Ask Dieter and assistant_answer)."""
    from core.notify import routes as notify_routes

    try:
        board_store().answer(notify_routes.store(), project_id, answer, start=project_builds.start_after_answer)
    except board.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/now", status_code=303)


@router.get("/apps/assistant/projects")
def assistant_projects_page(request: Request):
    return pages.projects_page(projects=assistant_project_rows())


@router.get("/apps/assistant/reading")
def assistant_reading_page(request: Request, show: str = ""):
    store = reading.ReadingStore(_db())
    return pages.reading_page(books=store.books(), show=show if show in reading.STATUSES else "",
                              suggestions=store.suggestions())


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
    return pages.project_page(project=project, actions=actions, goals=dicts_from_rows(_db().get_weekly_goals(project_id)),
                              blockers=dicts_from_rows(_db().get_blockers(project_id)), notes=notes, todos=todos,
                              home={"lives_in": lives_in, "label": repos.label_for(lives_in)},
                              activity=repo_store().last_activity(project_id) if lives_in != repos.HOME else None)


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
