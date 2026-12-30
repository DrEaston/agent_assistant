"""The Assistant's pages and forms: to-dos at a glance, projects (actions, steps, goals, blockers, notes), Reading.

Moved out of api.py. The older Codex project pieces (reviews, research results, plans) and the to-do (scheduler)
forms are still in api.py; move them here when you touch them.
"""

import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse

from core import now as core_now
from database import get_current_user_id

from . import board, calendar, clock, pages, project_builds, projects as project_helpers, reading, repos, time_tracking
from .diligence import adapter as diligence_adapter
from .diligence import memo as diligence_memo
from .diligence.store import DiligenceStore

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


def diligence_store():
    return DiligenceStore(_db())


def agents_away(user_id, builds=None):
    """Which agents are currently paused or offline: {role: until} or {role: True}."""
    if builds is None:
        try:
            from core.chat import routes as chat_routes
            builds = chat_routes.builds()
        except Exception:
            return {}
    away, now = {}, time.time()
    for role, call in (("claude", builds.paused_until), ("codex", builds.codex_paused_until),
                       ("antigravity", builds.antigravity_paused_until)):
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
    return pages.home_page(todos=items, done=done, projects=assistant_project_rows(), reading=counts,
                           calendar=calendar.Store(_db()).status(get_current_user_id()),
                           calendar_message=request.query_params.get("calendar", ""),
                           conflict=conflict, decision_count=0)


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
                     "category": project_helpers.suggested_category(
                         project.get("category"), project["name"], project.get("description") or ""),
                     "saved_category": project_helpers.category(project.get("category")),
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
        p["time"] = time_tracking.TimeStore(_db()).rollup(p["id"])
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
    rows = assistant_project_rows()
    for project in rows:
        project["number"] = project_helpers.label(project["id"])
    return pages.projects_page(projects=rows, categories=project_helpers.CATEGORIES)


@router.get("/apps/assistant/diligence")
def assistant_diligence_page(request: Request, q: str = "", error: str = ""):
    trials, summary = diligence_store().overview()
    summary.update(time_tracking.TimeStore(_db()).diligence_average())
    query = " ".join((q or "").split()).lower()[:100]
    if query:
        trials = [trial for trial in trials if query in trial["search_text"]]
    saved = {trial["nct_id"] for trial in diligence_store().trials()}
    starters = [{"nct_id": nct_id, "saved": nct_id in saved} for nct_id in diligence_adapter.STARTER_NCT_IDS]
    return pages.diligence_page(trials=trials, summary=summary, starters=starters, query=q[:100], error=error[:200])


@router.post("/apps/assistant/diligence/add")
def assistant_diligence_add(nct_id: str = Form(...)):
    try:
        diligence_store().save_trial(diligence_adapter.fetch_trial(nct_id))
    except diligence_adapter.TrialError as exc:
        from urllib.parse import urlencode
        return RedirectResponse(url="/apps/assistant/diligence?" + urlencode({"error": str(exc)}), status_code=303)
    return RedirectResponse(url="/apps/assistant/diligence", status_code=303)


def _diligence_trial_or_404(nct_id):
    try:
        trial = diligence_store().trial(nct_id)
    except diligence_adapter.TrialError as exc:
        raise HTTPException(status_code=404, detail="Trial not found") from exc
    if not trial:
        raise HTTPException(status_code=404, detail="Trial not found")
    return trial


def _diligence_reader_redirect(nct_id, error="", saved=""):
    from urllib.parse import urlencode
    params = {key: value for key, value in (("error", error), ("saved", saved)) if value}
    return RedirectResponse(url=f"/apps/assistant/diligence/{nct_id}" + ("?" + urlencode(params) if params else ""),
                            status_code=303)


@router.get("/apps/assistant/diligence/{nct_id}")
def assistant_diligence_reader(nct_id: str, error: str = "", saved: str = ""):
    trial = _diligence_trial_or_404(nct_id)
    notes = diligence_store().notes(trial["nct_id"])
    runway = diligence_adapter.runway_months(notes["cash_m"], notes["quarterly_burn_m"])
    return pages.diligence_reader_page(trial=trial, notes=notes, runway=runway,
                                       calibration=diligence_store().calibration(trial["nct_id"]),
                                       links=diligence_adapter.research_links(trial["protocol"]),
                                       error=error[:200], saved=saved[:20])


@router.post("/apps/assistant/diligence/{nct_id}/notes")
def assistant_diligence_notes(nct_id: str, biology: str = Form(""), design_stats: str = Form(""),
                              financial_context: str = Form(""), falsification: str = Form(""),
                              cash_m: str = Form(""), quarterly_burn_m: str = Form("")):
    trial = _diligence_trial_or_404(nct_id)
    try:
        diligence_store().save_notes(trial["nct_id"], biology, design_stats, financial_context, falsification,
                                     cash_m, quarterly_burn_m)
    except diligence_adapter.TrialError as exc:
        return _diligence_reader_redirect(trial["nct_id"], error=str(exc))
    return _diligence_reader_redirect(trial["nct_id"], saved="notes")


@router.post("/apps/assistant/diligence/{nct_id}/labels")
def assistant_diligence_labels(nct_id: str, ticker: str = Form(""), mechanism: str = Form("")):
    trial = _diligence_trial_or_404(nct_id)
    try:
        diligence_store().save_labels(trial["nct_id"], ticker, mechanism)
    except diligence_adapter.TrialError as exc:
        return _diligence_reader_redirect(trial["nct_id"], error=str(exc))
    return _diligence_reader_redirect(trial["nct_id"], saved="labels")


@router.post("/apps/assistant/diligence/{nct_id}/calibration")
def assistant_diligence_calibration(nct_id: str, verdict: str = Form(""), probability: str = Form(""),
                                    thesis: str = Form(""), paper_size: str = Form("")):
    trial = _diligence_trial_or_404(nct_id)
    try:
        diligence_store().save_draft(trial["nct_id"], verdict, probability, thesis, paper_size)
    except diligence_adapter.TrialError as exc:
        return _diligence_reader_redirect(trial["nct_id"], error=str(exc))
    return _diligence_reader_redirect(trial["nct_id"], saved="draft")


@router.post("/apps/assistant/diligence/{nct_id}/lock")
def assistant_diligence_lock(nct_id: str, confirm: str = Form("")):
    trial = _diligence_trial_or_404(nct_id)
    if confirm != "yes":
        return _diligence_reader_redirect(trial["nct_id"], error="Confirm the lock to stamp your prediction.")
    try:
        diligence_store().lock(trial["nct_id"])
    except diligence_adapter.TrialError as exc:
        return _diligence_reader_redirect(trial["nct_id"], error=str(exc))
    return _diligence_reader_redirect(trial["nct_id"], saved="lock")


@router.post("/apps/assistant/diligence/{nct_id}/resolve")
def assistant_diligence_resolve(nct_id: str, outcome: str = Form(""), source_note: str = Form(""),
                                correction: str = Form(""), confirm: str = Form("")):
    trial = _diligence_trial_or_404(nct_id)
    if confirm != "yes":
        return _diligence_reader_redirect(trial["nct_id"], error="Confirm the outcome to record it.")
    try:
        diligence_store().resolve(trial["nct_id"], outcome, source_note, correction=correction == "yes")
    except diligence_adapter.TrialError as exc:
        return _diligence_reader_redirect(trial["nct_id"], error=str(exc))
    return _diligence_reader_redirect(trial["nct_id"], saved="resolution")


def _diligence_memo_text(trial):
    store = diligence_store()
    return diligence_memo.render_memo(trial, store.notes(trial["nct_id"]), store.calibration(trial["nct_id"]))


@router.get("/apps/assistant/diligence/{nct_id}/memo")
def assistant_diligence_memo(nct_id: str):
    trial = _diligence_trial_or_404(nct_id)
    return pages.diligence_memo_page(trial=trial, memo=_diligence_memo_text(trial))


@router.get("/apps/assistant/diligence/{nct_id}/memo.md")
def assistant_diligence_memo_download(nct_id: str):
    trial = _diligence_trial_or_404(nct_id)
    return PlainTextResponse(_diligence_memo_text(trial), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{trial["nct_id"]}-memo.md"'})


@router.post("/apps/assistant/diligence/{nct_id}/time")
def assistant_diligence_time(nct_id: str, hours: float = Form(...)):
    trial = diligence_store().trial(nct_id)
    if not trial:
        raise HTTPException(status_code=404, detail="Trial not found")
    try:
        time_tracking.TimeStore(_db()).log(None, hours, diligence_nct_id=trial["nct_id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/apps/assistant/diligence", status_code=303)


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


def _project_photos(project_id):
    try:
        from core.media import connector as media_connector

        if media_connector._state.get("store") is not None:
            return media_connector.store().for_project(project_id)
    except Exception as exc:
        print(f"Warning: couldn't load photos for project {project_id}: {exc!r}")
    return []


def _project_notebooks(project_id):
    owner = get_current_user_id()
    if not owner:
        return []
    try:
        from core.chat.lab_notebooks import LabNotebookStore, families_for_project

        store = LabNotebookStore(_db())
        fams = families_for_project(project_id)
        if fams:
            store.ensure_synced(owner, families=fams)
        return store.list_for_project(owner, project_id)
    except Exception as exc:
        print(f"Warning: couldn't load research notebooks for project {project_id}: {exc!r}")
        return []


@router.get("/projects/{project_id}")
def project_detail(request: Request, project_id: int):
    """A project in the Assistant: next actions (with steps), goals, blockers, photos, notes (apps/assistant/pages.py)."""
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    store, actions = time_tracking.TimeStore(_db()), []
    time_summary = store.rollup(project_id)
    for action in dicts_from_rows(_db().get_recommended_actions(project_id)):
        steps = dicts_from_rows(_db().get_task_steps(action["id"]))
        actions.append(dict(action, done=action.get("status") == "done", logged_hours=store.action_logged(action["id"]), steps_total=len(steps),
                            steps_done=sum(1 for s in steps if s.get("status") == "done")))
    notes = [dict(n, when=str(n.get("created_at") or "")[:10]) for n in dicts_from_rows(_db().get_notes(project_id))]
    todos = [pages.todo_view(dict(r)) for r in _db().get_scheduler_items(status="open", limit=100)
             if dict(r).get("project_id") == project_id]
    lives_in = repo_store().lives_in(project_id)
    from core import project_prompts

    try:
        from core.chat import routes as chat_routes

        start = project_builds.manual_start_state(board_store(), chat_routes.builds(), project_id)
    except Exception as exc:
        print(f"Warning: the project page couldn't read Start now: {exc!r}")
        start = None
    return pages.project_page(start=start, project=project, actions=actions, goals=dicts_from_rows(_db().get_weekly_goals(project_id)),
                              blockers=dicts_from_rows(_db().get_blockers(project_id)), notes=notes, todos=todos,
                              photos=_project_photos(project_id), notebooks=_project_notebooks(project_id),
                              done=request.query_params.get("done", ""), error=request.query_params.get("error", ""),
                              home={"lives_in": lives_in, "label": repos.label_for(lives_in)},
                              activity=repo_store().last_activity(project_id) if lives_in != repos.HOME else None,
                              prompt=project_prompts.for_project(_db(), project), time=time_summary)


@router.get("/projects/{project_id}/notebooks")
def project_notebooks_index(request: Request, project_id: int):
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    notebooks = _project_notebooks(project_id)
    if notebooks:
        return RedirectResponse(url=notebooks[0]["url"], status_code=303)
    return pages.research_notebook_page(
        project=project, notebook=None, notebooks=[], done=request.query_params.get("done", "")
    )


@router.get("/projects/{project_id}/notebooks/{slug}")
def project_notebook_detail(request: Request, project_id: int, slug: str):
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    notebooks = _project_notebooks(project_id)
    notebook = next((nb for nb in notebooks if nb["slug"] == slug), None)
    if not notebook:
        raise HTTPException(status_code=404, detail="Research notebook not found")
    from core.chat.lab_notebooks import TRACKS, build_test_index
    from core.ui import is_pilot_scope

    user = getattr(request.state, "current_user", None)
    if user and user.get("role") == "admin" and not is_pilot_scope() and notebook["family"] in TRACKS:
        notebook["track"] = TRACKS[notebook["family"]]
        notebook["tests"] = build_test_index(notebook["payload"])
    return pages.research_notebook_page(
        project=project, notebook=notebook, notebooks=notebooks, done=request.query_params.get("done", "")
    )


@router.get("/projects/{project_id}/notebooks/{slug}/notebook.md")
def project_notebook_download(project_id: int, slug: str):
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    notebooks = _project_notebooks(project_id)
    notebook = next((nb for nb in notebooks if nb["slug"] == slug), None)
    if not notebook:
        raise HTTPException(status_code=404, detail="Research notebook not found")
    safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", slug).strip("-") or "notebook"
    return PlainTextResponse(
        notebook["content_markdown"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_slug}.md"'},
    )


@router.post("/projects/{project_id}/notebooks/sync")
def project_notebooks_sync(project_id: int):
    project = dict_from_row(_db().get_project_by_id(project_id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    owner = get_current_user_id()
    from core.chat.lab_notebooks import LabNotebookStore, families_for_project

    fams = families_for_project(project_id)
    updated = LabNotebookStore(_db()).sync_all(owner, families=fams) if (owner and fams) else []
    if updated:
        return RedirectResponse(url=f"{updated[0]['url']}?done={quote('Synced notebook from Lab history.')}", status_code=303)
    return RedirectResponse(
        url=f"/projects/{project_id}/notebooks?done={quote('No Lab runs recorded for this project yet.')}",
        status_code=303,
    )


@router.post("/projects/{project_id}/media/upload")
async def project_media_upload(project_id: int, file: list[UploadFile] = File(...), title: str = Form(""),
                               note: str = Form("")):
    """Upload one or more photos directly onto a project (kept immediately, readable by all AIs)."""
    from core.media import connector as media_connector
    from core.media.routes import MAX_FILES
    from core.media.store import MAX_BYTES, MAX_VIDEO_BYTES, Invalid

    if not _db().get_project_by_id(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    files = file[:MAX_FILES]
    skipped = len(file) - len(files)
    title = " ".join(title.split())
    store = media_connector.store()
    saved, duplicates, problems = 0, 0, []
    for n, upload in enumerate(files, 1):
        data = await upload.read(max(MAX_BYTES, MAX_VIDEO_BYTES) + 1)
        name = Path(upload.filename or "").stem.replace("_", " ").strip()
        if len(files) == 1:
            this = title or name or "Photo"
        else:
            this = f"{title} {n}" if title else name or f"Photo {n}"
        try:
            item = store.add(data, this, "you", note=note, file_name=upload.filename or "", project_id=project_id)
        except Invalid as exc:
            problems.append(f"{upload.filename or 'a file'}: {exc}" if len(files) > 1 else str(exc))
            continue
        if item.get("duplicate"):
            duplicates += 1
        else:
            saved += 1
    base = f"/projects/{project_id}"
    if len(files) == 1:
        if problems:
            return RedirectResponse(url=f"{base}?error={quote(problems[0])}", status_code=303)
        msg = "Photo already in Media and attached to this project." if duplicates else "Photo added to project."
        return RedirectResponse(url=f"{base}?done={quote(msg)}", status_code=303)
    parts = [f"Added {saved + duplicates} of {len(files)} photos."]
    if skipped:
        parts.append(f"Only the first {MAX_FILES} were taken; upload the other {skipped} again.")
    if problems:
        parts.append("Couldn't save " + "; ".join(problems) + ".")
    msg = " ".join(parts)
    key = "error" if not (saved or duplicates) else "done"
    return RedirectResponse(url=f"{base}?{key}={quote(msg)}", status_code=303)


@router.post("/projects/{project_id}/media/{media_id}/remove")
def project_media_remove(project_id: int, media_id: str):
    """Detach a photo from a project (file remains in /media)."""
    from core.media import connector as media_connector

    if not _db().get_project_by_id(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    media_connector.store().detach_from_project(media_id, project_id)
    return RedirectResponse(url=f"/projects/{project_id}?done={quote('Removed photo from project.')}", status_code=303)


@router.post("/projects/{project_id}/start-now")
def project_start_now(project_id: int):
    """Start the project's next action once, by hand (Studio #404). Local-repo projects queue for a worker that
    advertises that repository; a second tap while one is queued or running starts nothing."""
    from urllib.parse import quote

    if not _db().get_project_by_id(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    from core.chat import routes as chat_routes

    result = project_builds.start_now(board_store(), chat_routes.builds(), project_id)
    key = "done" if result["started"] else "error"
    return RedirectResponse(url=f"/projects/{project_id}?{key}={quote(result['say'])}", status_code=303)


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
    category: str = Form("Other"),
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
        category=project_helpers.category(category),
    )
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


@router.post("/projects/{project_id}/category")
def set_project_category(project_id: int, category: str = Form("Other")):
    """Change just a project's category from the Projects page."""
    if not dict_from_row(_db().get_project_by_id(project_id)):
        raise HTTPException(status_code=404, detail="Project not found")
    _db().update_project_details(project_id, category=project_helpers.category(category))
    return RedirectResponse(url="/apps/assistant/projects", status_code=303)


@router.get("/projects/{project_id}/actions/{action_id}")
def action_detail(request: Request, project_id: int, action_id: int):
    """A project action and its steps (apps/assistant/pages.py)."""
    store = time_tracking.TimeStore(_db())
    store.rollup(project_id)
    project = dict_from_row(_db().get_project_by_id(project_id))
    action = dict_from_row(_db().get_recommended_action(action_id))
    if not project or not action or action["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Task not found")
    steps = [dict(s, done=s.get("status") == "done") for s in dicts_from_rows(_db().get_task_steps(action_id))]
    return pages.action_page(project=project, action=dict(action, done=action.get("status") == "done",
                             logged_hours=store.action_logged(action_id)), steps=steps)


@router.post("/projects/{project_id}/actions/{action_id}/estimate")
def estimate_action_form(project_id: int, action_id: int, hours: str = Form("")):
    try:
        time_tracking.TimeStore(_db()).set_estimate(project_id, action_id, hours)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/projects/{project_id}/actions/{action_id}", status_code=303)


@router.post("/projects/{project_id}/time")
def log_project_time_form(project_id: int, hours: float = Form(...), action_id: int | None = Form(None),
                          note: str = Form(""), next: str = Form("")):
    try:
        time_tracking.TimeStore(_db()).log(project_id, hours, action_id=action_id, note=note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    target = next if next.startswith(f"/projects/{project_id}") else f"/projects/{project_id}"
    return RedirectResponse(url=target, status_code=303)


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
