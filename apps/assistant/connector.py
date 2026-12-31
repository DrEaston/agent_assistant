"""Assistant tools for Claude (core/connector) and Dieter's chat: to-dos, projects, and reading.

api.py calls configure() with the main database (it still owns the project and to-do tables).
"""

from datetime import date, datetime

from core.connector.tools import Tool, ToolError, ToolSet, connector_app, site_url, whole_number

from . import board as board_module
from . import clock
from . import repos
from . import project_builds
from . import projects as project_helpers
from . import repo_files
from . import time_tracking
from .reading import STATUS_LABELS, STATUSES, ReadingStore

_state = {"db": None, "board": None}


def configure(db):
    _state["db"] = db
    _state["board"] = board_module.Board(db)


def board():
    if _state["board"] is None:
        raise ToolError("The Assistant isn't set up.")
    return _state["board"]


def _notify():
    from core.notify import routes as notify_routes

    return notify_routes.store()


def _board_call(fn):
    try:
        return fn()
    except board_module.Invalid as exc:
        raise ToolError(str(exc)) from None


def board_view(args):
    projects = [dict(p, url=site_url(p["url"])) for p in board().panels()]
    times = time_tracking.TimeStore(db())
    for project in projects:
        project["time"] = times.rollup(project["id"])
    return {"projects": projects,
            "claude_lately": [{"ago": r["ago"], "summary": r["summary"], "project_id": r["project_id"]}
                              for r in board().last_runs(limit=5)],
            "board": site_url("/apps/assistant/board")}


def codex_status(args):
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    user_id = get_current_user_id()
    if user_id is None:
        raise ToolError("Sign in to Dieter first.")
    return chat_routes.builds().codex_status(user_id)


def codex_handoff(args):
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    try:
        if args.get("build_id") in (None, "", 0):
            return chat_routes.builds().handoff_all(get_current_user_id(), args.get("reset_at"))
        return chat_routes.builds().handoff_after_limit(get_current_user_id(), whole_number(args.get("build_id"), "build_id"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def runner_pause(args):
    """Inspect or explicitly change the local/manual pause for one build runner."""
    from core.chat import routes as chat_routes
    from database import get_current_user_id

    user_id = get_current_user_id()
    if user_id is None:
        raise ToolError("Sign in to Dieter first.")
    action = args.get("action") or "read"
    try:
        if action == "read":
            return chat_routes.builds().runner_pause_status(user_id, args.get("runner"))
        if args.get("authorized") is not True:
            raise ToolError("Set authorized to true only after Curtis explicitly asks for this pause change.")
        return chat_routes.builds().change_runner_pause(
            user_id, args.get("runner"), action, args.get("pause_kind") or "manual",
            connector_app.get() or "authenticated Dieter session", args.get("reason"),
            args.get("source") or "connector", args.get("expires_at"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def ask(args):
    project = _board_call(lambda: board().ask(_notify(), args.get("project_id"), args.get("question"), args.get("minutes")))
    return {"asked": True, "project": project["name"],
            "message": "It's in his For you list with a push, and the project shows as waiting on him."}


def set_waiting(args):
    project = _board_call(lambda: board().set_waiting(args.get("project_id"), args.get("waiting_on"),
                                                      args.get("note") or ""))
    return {"project": project["name"], "waiting_on": args.get("waiting_on")}


def answer(args):
    project = _board_call(lambda: board().answer(_notify(), args.get("project_id"), args.get("answer"),
                                                 start=project_builds.start_after_answer))
    build = project.get("build") or {}
    return {"saved": True, "project": project["name"], "claude_started": bool(build.get("started")),
            "message": build.get("say") or "On the project as a note; back to Claude."}


def claude_report(args):
    _board_call(lambda: board().report(args.get("summary"), args.get("project_id")))
    return {"reported": True}


def log_session(args):
    """One step for "log this on <project>": a note, the next action, who it's waiting on, and the Board line."""
    status = args.get("status") or "finished"
    if status not in ("started", "finished"):
        raise ToolError("status is started or finished.")
    if status == "started":
        project = _find_project(args.get("project"))
        _board_call(lambda: board().start_session(project["id"]))
        return {"started": True, "project": project["name"], "note": "Shows as running on Now until you log it finished."}
    done = " ".join(str(args.get("done") or "").split())[:1500]
    if not done:
        raise ToolError("What was done?")
    following = " ".join(str(args.get("next") or "").split())[:300]
    waiting = args.get("waiting_on")
    if waiting not in (None, "", "you", "claude", "nobody"):
        raise ToolError("waiting_on is you, claude or nobody.")
    question = " ".join(str(args.get("question") or "").split())[:500]
    project = _find_project(args.get("project"))
    local_day = clock.today()
    when = f"{local_day.strftime('%b')} {local_day.day}"
    note = f"From a Claude chat, {when}: Done: {done}" + (f" Next: {following}" if following else "")
    db().add_note(project["id"], note)
    if following:
        db().add_recommended_action(project["id"], following, "medium")
    if question:
        _board_call(lambda: board().ask(_notify(), project["id"], question))
    elif waiting == "you":
        _board_call(lambda: board().handoff(_notify(), project["id"], following or "Open this project for your next step."))
    elif waiting:
        _board_call(lambda: board().set_waiting(project["id"], waiting, ""))
    _board_call(lambda: board().report(f"{project['name']}: {done}"[:600], project["id"]))
    _board_call(lambda: board().finish_session(project["id"]))
    return {"logged": True, "project": project["name"], "url": site_url(f"/projects/{project['id']}"),
            "next_action_added": bool(following),
            "waiting_on": "you" if question else (waiting or "unchanged")}


def _find_project(ref):
    """A project from its name (or id): exact name first, then part of a name; two matches are asked about."""
    text = str(ref or "").strip()
    if not text:
        raise ToolError("Which project? Give its name.")
    projects = [dict(r) for r in db().get_all_projects()]
    if text.isdigit():
        found = [p for p in projects if p["id"] == int(text)]
        if found:
            return found[0]
    wanted = text.lower()
    for found in ([p for p in projects if p["name"].lower() == wanted],
                  [p for p in projects if wanted in p["name"].lower()]):
        if len(found) == 1:
            return found[0]
        if found:
            raise ToolError("More than one project matches: " + "; ".join(f"{p['name']} (id {p['id']})" for p in found[:5])
                            + ". Ask which, then call again with its name or id.")
    raise ToolError(f"No project matches {text!r}. assistant_list_projects shows them.")


def db():
    if _state["db"] is None:
        raise ToolError("The Assistant isn't set up.")
    return _state["db"]


def reading():
    return ReadingStore(db())


def _row(r):
    return dict(r) if r else None


def _date(value):
    """"2026-11-27" (or empty for no date). Claude works dates out from 'Friday'; the server checks them."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        raise ToolError("Dates are YYYY-MM-DD, like 2026-11-27.") from None


# ---------------------------------------------------------------- to-dos

def _todo(item):
    return {"id": item["id"], "title": item.get("title") or "", "date": (item.get("scheduled_for") or "")[:10],
            "notes": item.get("notes") or "", "done": item.get("status") == "done",
            "project": item.get("project_name") or "", "url": item.get("url") or ""}


def _todo_url(value):
    """A local Dieter path or an ordinary web address; empty clears it."""
    text = str(value or "").strip()[:2000]
    if text and not ((text.startswith("/") and not text.startswith("//")) or
                     text.startswith("https://") or text.startswith("http://")):
        raise ToolError("A to-do link must start with /, https://, or http://.")
    return text


def list_todos(args):
    open_items = [_todo(dict(r)) for r in db().get_scheduler_items(status="open", limit=100)]
    answer = {"today": clock.today().isoformat(), "open": open_items, "waiting_on_him": _waiting_on_him()}
    if args.get("include_done"):
        answer["recently_done"] = [_todo(dict(r)) for r in db().get_recent_completed_scheduler_items(limit=10)]
    return answer


def _waiting_on_him():
    """His whole To do list (the number on the Ask bar): check-ins, questions, things to check, overdue to-dos."""
    try:
        from core.notify import routes as notify_routes
        from database import get_current_user_id
        user = dict(db().get_user_by_id(get_current_user_id()) or {})
        items = notify_routes.store().for_you(user.get("id"), admin=user.get("role") == "admin")
    except Exception as exc:
        print(f"Warning: To do list unavailable: {exc!r}")
        return []
    return [{"title": i.get("title"), "from": i.get("app_label") or i.get("app"),
             "url": site_url(i["url"]) if i.get("url") else ""} for i in items]


def _owned_todo(todo_id):
    item = _row(db().get_scheduler_item(whole_number(todo_id, "todo_id")))
    if not item:
        raise ToolError(f"There's no to-do {todo_id}. Use assistant_list_todos.")
    return item


def add_todo(args):
    title = " ".join(str(args.get("title") or "").split())[:200]
    if not title:
        raise ToolError("What's the to-do?")
    todo_id = db().add_scheduler_item(title, scheduled_for=_date(args.get("date")), notes=str(args.get("notes") or "")[:2000],
                                      url=_todo_url(args.get("url")),
                                      source="dieter")
    saved = dict(db().get_scheduler_item(todo_id))
    from apps.assistant import calendar
    from database import get_current_user_id
    calendar.Sync(db()).sync(saved, get_current_user_id())
    return _todo(saved)


def update_todo(args):
    item = _owned_todo(args.get("todo_id"))
    db().update_scheduler_item(item["id"], title=(str(args["title"])[:200] if args.get("title") else None),
                               scheduled_for=(_date(args["date"]) if "date" in args else None),
                               notes=(str(args["notes"])[:2000] if "notes" in args else None),
                               url=(_todo_url(args["url"]) if "url" in args else None))
    saved = dict(db().get_scheduler_item(item["id"]))
    if "date" in args and (item.get("scheduled_for") or "")[:10] != (saved.get("scheduled_for") or "")[:10]:
        from database import get_current_user_id
        _notify().done_prefix(get_current_user_id(), f"todo:{item['id']}:")
    from apps.assistant import calendar
    from database import get_current_user_id
    calendar.Sync(db()).sync(saved, get_current_user_id())
    return _todo(saved)


def complete_todo(args):
    item = _owned_todo(args.get("todo_id"))
    from core.notify import routes as notify_routes
    from database import get_current_user_id
    from core.notify.store import complete_todo as complete_todo_service
    complete_todo_service(db(), notify_routes.store(), get_current_user_id(), item["id"],
                          args.get("done", True) is not False)
    saved = dict(db().get_scheduler_item(item["id"]))
    from apps.assistant import calendar
    calendar.Sync(db()).sync(saved, get_current_user_id())
    return _todo(saved)


# ---------------------------------------------------------------- projects

def _project(project_id):
    project = _row(db().get_project_by_id(whole_number(project_id, "project_id")))
    if not project:
        raise ToolError(f"There's no project {project_id}. Use assistant_list_projects.")
    return project


def list_projects(args):
    return {"projects": [{"id": p["id"], "project_number": project_helpers.label(p["id"]),
                          "name": p["name"], "status": p.get("status") or "active",
                          "category": project_helpers.category(p.get("category")), "about": (p.get("description") or "")[:160],
                          "open_actions": len(db().get_open_recommended_actions(p["id"])),
                          "url": site_url(f"/projects/{p['id']}")}
                         for p in (dict(r) for r in db().get_all_projects())]}


def search_projects(args):
    """Bounded, read-only retrieval over visible project records; no model or index call."""
    query = " ".join(str(args.get("query") or "").split())[:200]
    if not query:
        raise ToolError("What project should I find?")
    exact_id = project_helpers.parse_identifier(query)
    include_inactive = bool(args.get("include_archived")) or exact_id is not None
    words = [word.lower() for word in query.split() if len(word) > 1]
    found = []
    for row in db().get_visible_projects(include_inactive=include_inactive):
        project = dict(row)
        if project.get("status") != "active" and not include_inactive:
            continue
        notes = [dict(n) for n in db().get_notes(project["id"])][:15]
        actions = [dict(a) for a in db().get_recommended_actions(project["id"])]
        fields = {"name": project.get("name") or "", "description": project.get("description") or "",
                  "notes": " ".join(n.get("content") or "" for n in notes),
                  "actions": " ".join(a.get("action") or "" for a in actions)}
        matches = [name for name, text in fields.items() if words and all(word in text.lower() for word in words)]
        exact_name = project["name"].strip().lower() == query.lower()
        exact_number = exact_id == project["id"]
        if not (exact_number or exact_name or matches):
            continue
        open_actions = [a for a in actions if a.get("status") == "open"]
        score = 100 if exact_number else 90 if exact_name else 10 + len(matches)
        found.append((score, {"id": project["id"], "project_number": project_helpers.label(project["id"]),
            "name": project["name"], "status": project.get("status") or "active",
            "category": project_helpers.category(project.get("category")),
            "next_action": (open_actions[0].get("action") or "") if open_actions else "",
            "matched_in": ["project number"] if exact_number else (["name"] if exact_name else matches),
            "url": site_url(f"/projects/{project['id']}")}))
    return {"query": query, "projects": [item for _, item in sorted(found, key=lambda item: (-item[0], item[1]["name"]))[:10]],
            "guidance": "Read a matching project before answering. Cite recorded fields; label suggestions and say when context is missing."}


def get_project(args):
    # Concurrent lookups can reuse the same SQLite statements on the shared
    # connection. Keep the whole read together with schema setup and commits.
    with db()._write_lock:
        return _read_project(_project(args.get("project_id")))


def _read_project(project):
    times = time_tracking.TimeStore(db())
    time_summary = times.rollup(project["id"])
    actions = []
    for a in (dict(r) for r in db().get_recommended_actions(project["id"])):
        steps = [dict(s) for s in db().get_task_steps(a["id"])]
        actions.append({"id": a["id"], "action": a.get("action") or "", "priority": a.get("priority") or "",
                        "estimated_hours": a.get("estimated_hours"), "logged_hours": times.action_logged(a["id"]),
                        "done": a.get("status") == "done",
                        "steps": [{"id": s["id"], "step": s.get("step") or "", "done": s.get("status") == "done"} for s in steps]})
    media_items = []
    try:
        from core.media import connector as media_connector

        if media_connector._state.get("store") is not None:
            for item in media_connector.store().for_project(project["id"]):
                entry = {
                    "id": item["id"],
                    "title": item["title"],
                    "kind": item["kind"],
                    "size": f"{item['width']}x{item['height']} {item['format']}",
                    "made_by": item["who"],
                    "url": site_url(item["page"]),
                }
                if item.get("note"):
                    entry["note"] = item["note"]
                if item.get("source"):
                    entry["source"] = item["source"]
                media_items.append(entry)
    except Exception as exc:
        print(f"Warning: couldn't load media for project {project['id']}: {exc!r}")
    return {"id": project["id"], "project_number": project_helpers.label(project["id"]),
            "name": project["name"], "status": project.get("status") or "active",
            "category": project_helpers.category(project.get("category")), "description": project.get("description") or "",
            "time": time_summary,
            "lives_in": repos.Repos(db()).lives_in(project["id"]),
            "actions": actions,
            "goals": [{"id": g["id"], "goal": g.get("goal") or "", "done": bool(g.get("completed"))}
                      for g in (dict(r) for r in db().get_weekly_goals(project["id"]))],
            "blockers": [{"id": b["id"], "blocker": b.get("description") or ""}
                         for b in (dict(r) for r in db().get_blockers(project["id"]))],
            "media": media_items,
            "recent_notes": [{"when": str(n.get("created_at") or "")[:10], "note": n.get("content") or ""}
                             for n in (dict(r) for r in db().get_notes(project["id"]))][:15],
            "url": site_url(f"/projects/{project['id']}")}


def add_note(args):
    project = _project(args.get("project_id"))
    text = str(args.get("note") or "").strip()[:4000]
    if not text:
        raise ToolError("The note is empty.")
    db().add_note(project["id"], text)
    return {"added": True, "project": project["name"]}


def add_action(args):
    project = _project(args.get("project_id"))
    text = " ".join(str(args.get("action") or "").split())[:300]
    if not text:
        raise ToolError("What's the action?")
    priority = args.get("priority") if args.get("priority") in ("high", "medium", "low") else "medium"
    action_id = db().add_recommended_action(project["id"], text, priority)
    estimate = None
    if args.get("estimated_hours") is not None:
        try:
            estimate = time_tracking.TimeStore(db()).set_estimate(project["id"], action_id, args["estimated_hours"])
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    return {"id": action_id, "action": text, "project": project["name"], "estimated_hours": estimate}


def create_project(args):
    name = " ".join(str(args.get("name") or "").split())[:120]
    if not name:
        raise ToolError("What's the project called?")
    existing = [dict(p) for p in db().get_all_projects() if dict(p)["name"].strip().lower() == name.lower()]
    if existing:
        raise ToolError(f"There's already a project called {name} (id {existing[0]['id']}).")
    kind = args.get("kind") if args.get("kind") in ("general", "research", "technical") else "general"
    project_id = db().add_project(name, str(args.get("description") or "").strip()[:20000], project_type=kind)
    return {"id": project_id, "name": name, "url": site_url(f"/projects/{project_id}")}


PROJECT_STATUSES = ("active", "paused", "done", "archived")


def update_project(args):
    """Rename a project or replace its description (the project's standing context, e.g. a roadmap)."""
    project = _project(args.get("project_id"))
    name = " ".join(str(args.get("name") or "").split())[:120] or None
    description = args.get("description")
    status = args.get("status")
    lives_in = args.get("lives_in")
    if status is not None and status not in PROJECT_STATUSES:
        raise ToolError("status is active, paused, done or archived.")
    if name is None and description is None and status is None and lives_in is None:
        raise ToolError("Give a new name, description, status or lives_in.")
    if lives_in is not None:
        try:
            lives_in = repos.Repos(db()).set_lives_in(project["id"], lives_in)
        except repos.Invalid as exc:
            raise ToolError(str(exc)) from None
    if name is not None or description is not None:
        db().update_project_details(project["id"], name=name,
                                    description=None if description is None else str(description).strip()[:20000])
    if status is not None:
        db().update_project_status(project["id"], status)  # anything but active leaves his board and project list
    return {"id": project["id"], "name": name or project["name"], "status": status or project.get("status") or "active",
            "lives_in": lives_in or repos.Repos(db()).lives_in(project["id"]),
            "url": site_url(f"/projects/{project['id']}")}


def _action(action_id):
    action = _row(db().get_recommended_action(whole_number(action_id, "action_id")))
    if not action:
        raise ToolError(f"There's no action {action_id}. Use assistant_get_project.")
    _project(action["project_id"])  # someone else's project isn't found
    return action


def add_action_step(args):
    action = _action(args.get("action_id"))
    text = " ".join(str(args.get("step") or "").split())[:300]
    if not text:
        raise ToolError("What's the step?")
    step_id = db().add_task_step(action["id"], text)
    return {"id": step_id, "step": text, "action": action.get("action") or ""}


def complete_action(args):
    action = _row(db().get_recommended_action(whole_number(args.get("action_id"), "action_id")))
    if not action:
        raise ToolError(f"There's no action {args.get('action_id')}. Read the project for its actions.")
    _project(action["project_id"])  # yours (or shared with you)
    if args.get("done", True) is False:
        db().reopen_recommended_action(action["id"])
    else:
        db().mark_recommended_action_complete(action["id"])
    return {"id": action["id"], "action": action.get("action") or "", "done": args.get("done", True) is not False}


# ---------------------------------------------------------------- reading

def _book_view(b):
    out = {"id": b["id"], "title": b["title"], "author": b["author"], "high_priority": bool(b["high_priority"]),
           "status": b["status"]}
    if b.get("rating"):
        out["rating"] = b["rating"]
    if b.get("thoughts"):
        out["thoughts"] = b["thoughts"]
    return out


def reading_list(args):
    status = args.get("status") or None
    if status and status not in STATUSES:
        raise ToolError(f"status is one of: {', '.join(STATUSES)}.")
    store = reading()
    answer = {"books": [_book_view(b) for b in store.books(status)]}
    if args.get("bookstore"):
        answer["bookstore_checklist"] = [{"author": g["author"], "shelf_key": g["key"], "shelf_checked": g["checked"],
                                          "books": [("★ " if b["high_priority"] else "") + b["title"] for b in g["books"]]}
                                         for g in store.checklist()]
    return answer


def add_book(args):
    try:
        book_id = reading().add(args.get("title"), args.get("author") or "", bool(args.get("high_priority")),
                                args.get("status") or "want", args.get("notes") or "")
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return _book_view(reading().book(book_id))


def _book(args):
    store = reading()
    if args.get("book_id"):
        book = store.book(whole_number(args["book_id"], "book_id"))
        if book:
            return book
    matches = store.find(args.get("title") or "")
    if not matches:
        raise ToolError("No book matches that. Use assistant_reading_list to see them.")
    if len(matches) > 1 and not args.get("book_id"):
        raise ToolError("More than one book matches: " + "; ".join(f"{b['title']} by {b['author']} (id {b['id']})"
                                                                     for b in matches[:5]) + ". Give book_id.")
    return matches[0]


def update_book(args):
    book = _book(args)
    try:
        reading().update(book["id"], status=args.get("status"), high_priority=args.get("high_priority"),
                         notes=args.get("notes"), title=args.get("new_title"), author=args.get("author"),
                         rating=args.get("rating"), thoughts=args.get("thoughts"))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return _book_view(reading().book(book["id"]))


def reading_taste(args):
    return reading().taste()


def suggest_books(args):
    who = str(args.get("assistant") or "").strip().lower()
    result = reading().suggest(args.get("books") or [], args.get("asked_for") or "", who)
    result["message"] = (f"{len(result['added'])} suggestion(s) wait for Curtis's OK on the Reading page "
                         f"({site_url('/apps/assistant/reading')}) and Today. Don't treat them as on his shelf.")
    return result


def check_shelf(args):
    store = reading()
    if args.get("finish_visit"):
        store.finish_visit()
        return {"bookstore": "Checklist cleared for the next trip."}
    wanted = str(args.get("author") or "").lower().strip()
    groups = [g for g in store.checklist() if wanted and (wanted in g["author"].lower() or wanted in g["key"])]
    if not groups:
        raise ToolError("No author on the bookstore checklist matches that.")
    for g in groups:
        store.check_shelf(g["key"], args.get("checked", True) is not False)
    return {"checked": [g["author"] for g in groups], "checked_on": args.get("checked", True) is not False}


CHAT_NOTES = """Assistant: Curtis's to-dos (with optional dates; due ones show on his Today page), his projects (description,
next actions with steps, goals, blockers, notes) and his reading list (assistant_ tools). "Remind me to X on Friday" is a
to-do with that date: work the date out from today (in assistant_list_todos) and say the day back. Reading: books he
wants, grouped by author, with ★ high priority and a status (want, found, owned, reading, read). At a bookstore he
checks author shelves off (assistant_check_shelf); that only means he looked, not that he found a book. "I found
Borne" sets that book's status to found. Give the bookstore checklist compactly: one line per author, ★ titles first.
Work board: when you opened the chat with a question Claude asked about a project (he's on /projects/<id>), #N in that
question usually refers to an action ID on this project (not a Studio report) — call assistant_get_project(project_id)
to read its actions and recent notes before replying. If he asks what it means (e.g. "What?"), explain the action and
why Claude asked in plain English instead of calling log_for_later. When he actually answers the question, save it with
assistant_answer (that project_id, his words), then thank him briefly."""

def _allowed_repos():
    return repo_files.allowed_repos(repos.Repos(db()), [dict(p) for p in db().get_all_projects()])


def repo_files_tool(args):
    try:
        return {"files": repo_files.list_folder(_allowed_repos(), args.get("repo"), args.get("path") or "")}
    except repo_files.Refused as e:
        raise ToolError(str(e)) from None


def repo_read(args):
    try:
        return repo_files.read_file(_allowed_repos(), args.get("repo"), args.get("path"))
    except repo_files.Refused as e:
        raise ToolError(str(e)) from None


TODO_ID = {"todo_id": {"type": "integer", "description": "From assistant_list_todos."}}
PROJECT_ID = {"project_id": {"type": "integer", "description": "From assistant_list_projects."}}
DATE = {"type": "string", "description": "YYYY-MM-DD, or empty for no date."}


def tools():
    return ToolSet("assistant", [
        Tool("assistant_codex_handoff", "Hand Claude's work to Codex",
             "Use only when Curtis says Claude is out of usage. Pauses Claude, stops its fast failures counting as "
             "'stuck', and queues the latest failed Claude build of each report, project or chat from the last day "
             "for the Codex worker on his PC. build_id: just that one build. reset_at: optional Unix time when "
             "Claude usage resets.", codex_handoff,
             {"build_id": {"type": "integer"}, "reset_at": {"type": "number"}}),
        Tool("assistant_codex_status", "Codex worker and builds",
             "Read when the PC worker last checked in, its paused state, and recent Codex builds with their "
             "status and pull request. A check-in does not mean it claimed a build.", codex_status, {}, read_only=True),
        Tool("assistant_runner_pause", "Inspect or change a runner pause",
             "Read Claude, Codex, or Antigravity pause state. Set a time-limited manual pause, or clear a manual "
             "pause, local hold or both (pause_kind all, clear only). Clearing rechecks the queue immediately. "
             "Only change a pause after Curtis explicitly authorizes that exact change. Changes record "
             "the signed-in connector as actor plus reason, source and expiry. This affects new claims only; it never "
             "stops active builds.", runner_pause,
             {"runner": {"type": "string", "enum": ["claude", "codex", "antigravity"]},
              "action": {"type": "string", "enum": ["read", "set", "clear"]},
              "pause_kind": {"type": "string", "enum": ["manual", "local", "all"]},
              "expires_at": {"type": "number", "description": "Unix time; required for set."},
              "reason": {"type": "string"}, "source": {"type": "string"},
              "authorized": {"type": "boolean"}}, ("runner",)),
        Tool("assistant_list_todos", "To-dos and everything waiting on him",
             "Open to-dos (date, notes), today's date, and waiting_on_him: his whole To do list, the same items as "
             "the number on the Ask bar (check-ins, questions for him, things to check, overdue to-dos). Use it "
             "when he asks what he has to do. include_done adds recently finished to-dos.", list_todos, {"include_done": {"type": "boolean"}}, read_only=True),
        Tool("assistant_board", "The work board",
             "Every active project: next action, latest note, and who it's waiting on (you = Curtis, claude, nobody), "
             "plus what Claude's scheduled sessions did lately. Start here to pick what to work on.", board_view, {},
             read_only=True),
        Tool("assistant_ask", "Ask Curtis something about a project",
             "When you need his decision or information to continue a project: the question goes to his For you list "
             "with a push, and the project shows as waiting on him. One clear question; don't guess instead. He reads it "
             "days later on his phone without the chat: say in the question what's going on and why it's blocked, in "
             "plain words, and what each answer would lead to. First check the answer isn't already in the project's "
             "notes.", ask,
             {"project_id": {"type": "integer"}, "question": {"type": "string"}}, ("project_id", "question")),
        Tool("assistant_set_waiting", "Who a project is waiting on",
             "waiting_on: you (Curtis), claude, or nobody (ready to pick up), with a short note why.", set_waiting,
             {"project_id": {"type": "integer"}, "waiting_on": {"type": "string", "enum": ["you", "claude", "nobody"]},
              "note": {"type": "string"}}, ("project_id", "waiting_on")),
        Tool("assistant_answer", "Save his answer to Claude's question",
             "When Dieter opened the chat with Claude's question about a project (on its page) and he answers: his "
             "answer, in his words. It goes on the project and the project goes back to Claude.", answer,
             {"project_id": {"type": "integer"}, "answer": {"type": "string"}}, ("project_id", "answer")),
        Tool("assistant_claude_report", "Report what a Claude session did",
             "At the end of a scheduled Claude session: what you did, in one or two sentences (and the project). "
             "Shows on his board under Claude.", claude_report,
             {"summary": {"type": "string"}, "project_id": {"type": "integer"}}, ("summary",)),
        Tool("assistant_log_session", "Log a Claude session on a project",
             "Save work done in this chat onto one of his projects in one step: a note (what was done, what's next), "
             "the next action, who it's waiting on, and a line on his Board. project is its name (or id). Use it when "
             "he says 'log this on <project>' and at the end of a piece of work. question (optional) goes to his For "
             "you list and makes the project wait on him. At the start of a session on a project, call it with status "
             "'started' (nothing else needed) so Now shows it running; the finishing call clears it.", log_session,
             {"project": {"type": "string", "description": "A name like 'Trainer', or its id."},
              "done": {"type": "string", "description": "What was done."},
              "next": {"type": "string", "description": "What's next (optional)."},
              "waiting_on": {"type": "string", "enum": ["you", "claude", "nobody"]},
              "question": {"type": "string"},
              "status": {"type": "string", "enum": ["started", "finished"], "description": "started = show it running."}},
             ("project",), claude_only=True),
        Tool("assistant_add_todo", "Add a to-do", "A to-do or reminder, optionally with a date and a link to do it.", add_todo,
             {"title": {"type": "string"}, "date": DATE, "notes": {"type": "string"},
              "url": {"type": "string", "description": "Dieter path or web address where Curtis does it."}}, ("title",)),
        Tool("assistant_update_todo", "Change a to-do", "New title, date (empty clears it), notes, or link.", update_todo,
             dict(TODO_ID, title={"type": "string"}, date=DATE, notes={"type": "string"},
                  url={"type": "string", "description": "Dieter path or web address; empty clears it."}), ("todo_id",)),
        Tool("assistant_complete_todo", "Finish a to-do", "Mark a to-do done (done false reopens it).", complete_todo,
             dict(TODO_ID, done={"type": "boolean"}), ("todo_id",)),
        Tool("assistant_repo_files", "List a project repo's folder",
             "List a folder in a GitHub repo a project lives in (its lives_in, github:owner/repo), read-only. Use it "
             "to find the text files that answer a question (e.g. metadata/).", repo_files_tool,
             {"repo": {"type": "string", "description": "owner/repo, from a project's lives_in."},
              "path": {"type": "string", "description": "Folder, or empty for the top."}}, ("repo",), read_only=True),
        Tool("assistant_repo_read", "Read a text file from a project repo",
             "One text file (up to about 200 KB) from a GitHub repo a project lives in, read-only. Not data/ or runs/.",
             repo_read, {"repo": {"type": "string"}, "path": {"type": "string"}}, ("repo", "path"), read_only=True),
        Tool("assistant_list_projects", "Projects", "Active projects with how many actions are open.", list_projects,
             read_only=True),
        Tool("assistant_search_projects", "Find projects",
             "Find visible projects by P-number, name, description, notes, or actions. Exact P-number searches may "
             "return inactive work with its status; set include_archived when explicitly asking for archived/done work. "
             "Read the chosen project before answering and distinguish recorded decisions from suggestions.",
             search_projects, {"query": {"type": "string"}, "include_archived": {"type": "boolean"}},
             ("query",), read_only=True),
        Tool("assistant_get_project", "Read a project", "A project's description, actions (with steps), goals, "
             "blockers and recent notes.", get_project, PROJECT_ID, ("project_id",), read_only=True),
        Tool("assistant_add_project_note", "Add a project note", "Add a note to a project.", add_note,
             dict(PROJECT_ID, note={"type": "string"}), ("project_id", "note")),
        Tool("assistant_add_project_action", "Add a next action", "Add a next action to a project.", add_action,
             dict(PROJECT_ID, action={"type": "string"}, priority={"type": "string", "enum": ["high", "medium", "low"]},
                  estimated_hours={"type": "number", "minimum": 0.01, "description": "Optional time estimate in hours."}),
             ("project_id", "action")),
        Tool("assistant_create_project", "Start a project",
             "A new project with a description (its standing context: goals, roadmap, decisions). kind: general, "
             "research or technical.", create_project,
             {"name": {"type": "string"}, "description": {"type": "string"},
              "kind": {"type": "string", "enum": ["general", "research", "technical"]}}, ("name",)),
        Tool("assistant_update_project", "Change a project",
             "Rename a project, replace its description, or set its status. Read it first (assistant_get_project): "
             "the description is replaced whole. status: active, paused, done or archived; anything but active takes "
             "it off his board and project list (only when he says so). lives_in says where the project's work lives: "
             "dieter (the default), local:<repo folder> for a repo on his PC, or github:<owner>/<repo>. Projects that live "
             "elsewhere are followed through git hooks (commits become notes) and Always on never starts builds on them.",
             update_project,
             dict(PROJECT_ID, name={"type": "string"}, description={"type": "string"}, lives_in={"type": "string"},
                  status={"type": "string", "enum": ["active", "paused", "done", "archived"]}), ("project_id",)),
        Tool("assistant_add_action_step", "Add a step to an action",
             "Break a project's next action into checklist steps.", add_action_step,
             {"action_id": {"type": "integer", "description": "From assistant_get_project."},
              "step": {"type": "string"}}, ("action_id", "step")),
        Tool("assistant_complete_project_action", "Finish a next action", "Mark a project action done (done false "
             "reopens it).", complete_action, {"action_id": {"type": "integer"}, "done": {"type": "boolean"}},
             ("action_id",)),
        Tool("assistant_reading_list", "Reading list", "Books by author with ★ priority and status. bookstore true adds "
             "the bookstore checklist (authors A-Z with the books he's looking for, and which shelves he's checked).",
             reading_list, {"status": {"type": "string", "enum": list(STATUSES)}, "bookstore": {"type": "boolean"}},
             read_only=True),
        Tool("assistant_add_book", "Add a book", "Add a book he wants (or already has, with status).", add_book,
             {"title": {"type": "string"}, "author": {"type": "string"}, "high_priority": {"type": "boolean"},
              "status": {"type": "string", "enum": list(STATUSES)}, "notes": {"type": "string"}}, ("title",)),
        Tool("assistant_update_book", "Update a book", "Change a book's status (found, owned, reading, read, "
             "passed_on), ★ priority, notes, or once read his rating (1-5) and thoughts. Find it by title words or "
             "book_id.", update_book,
             {"title": {"type": "string", "description": "Words from the title to find it."},
              "book_id": {"type": "integer"}, "status": {"type": "string", "enum": list(STATUSES)},
              "high_priority": {"type": "boolean"}, "notes": {"type": "string"}, "new_title": {"type": "string"},
              "author": {"type": "string"}, "rating": {"type": "integer", "minimum": 1, "maximum": 5},
              "thoughts": {"type": "string"}}),
        Tool("assistant_reading_taste", "His reading taste",
             "Read this before suggesting books: what he rated (with his thoughts), authors he loves, what he turned "
             "down, and everything already on his shelf.", reading_taste, {}, read_only=True),
        Tool("assistant_suggest_books", "Suggest books",
             "When he asks for book ideas: first ask 2-4 short questions (mood, length, what to avoid), read "
             "assistant_reading_taste, then suggest up to 5 books, each with a one-line reason tied to his taste. They "
             "wait for his OK (keep or skip) on the Reading page; books already on his shelf or turned down are left "
             "out.", suggest_books,
             {"books": {"type": "array", "items": {"type": "object", "properties": {
                 "title": {"type": "string"}, "author": {"type": "string"},
                 "reason": {"type": "string", "description": "One line: why it fits him."}},
                 "required": ["title", "author", "reason"]}},
              "asked_for": {"type": "string", "description": "What he asked for, in his words."},
              "assistant": {"type": "string", "enum": ["claude", "chatgpt", "dieter"], "description": "Who you are."}},
             ("books", "asked_for", "assistant")),
        Tool("assistant_check_shelf", "Bookstore shelf", "At a bookstore: mark an author's shelf checked (checked false "
             "unchecks), or finish_visit true to clear the checklist for next time.", check_shelf,
             {"author": {"type": "string"}, "checked": {"type": "boolean"}, "finish_visit": {"type": "boolean"}}),
    ])
