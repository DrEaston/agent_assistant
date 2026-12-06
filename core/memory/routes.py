"""The Memory page (/memory): everything Dieter remembers about the signed-in person; edit, delete or add a note,
set a note's level, import an export, and see when chats read private or restricted notes.

Only that person's notes, always: a coach who can see their Trainer pages never sees this. Plain form posts that
redirect back. /memory/api/unlock is Ask Dieter's Unlock button: it needs his signed-in browser (the connector's
token doesn't reach it), and the grant it returns stays in that browser.
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi import Body
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core import ui

from . import connector
from . import crypto
from .store import KINDS, export_notes, LEVELS, MAX_IMPORT_BYTES, MAX_TEXT, UNLOCK_MINUTES, Invalid, read_export

APP = {"id": "memory", "title": "Memory", "nav_label": "Memory", "accent": "today"}

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_templates.globals.update(kinds=KINDS, levels=LEVELS, max_text=MAX_TEXT, unlock_minutes=UNLOCK_MINUTES,
                          key_ready=crypto.available)


def on_page(handler):
    """Run a page handler as his own Memory page: every level visible, to him only."""
    import functools
    import inspect

    if inspect.iscoroutinefunction(handler):
        @functools.wraps(handler)
        async def run_async(*args, **kwargs):
            with connector.access("page"):
                return await handler(*args, **kwargs)
        return run_async

    @functools.wraps(handler)
    def run(*args, **kwargs):
        with connector.access("page"):
            return handler(*args, **kwargs)
    return run


def render(template, request, **context):
    context.setdefault("app", APP)
    context.setdefault("page_url", str(request.url.path))
    return HTMLResponse(_templates.get_template(template).render(**context))


def back(message=None, error=None, anchor=""):
    url = "/memory"
    if message:
        url += f"?done={quote(message)}"
    elif error:
        url += f"?error={quote(error)}"
    return RedirectResponse(url + anchor, status_code=303)


@router.get("/memory")
@on_page
def memory_home(request: Request):
    """The page. Each part loads on its own: one that fails is left out and logged (the kind of error and where,
    never a note's text), so the rest still shows (Studio #57)."""
    store = connector.store()
    _quietly("starting the memory pass", lambda: _learn_soon(store))
    try:
        notes = store.notes()
    except Exception as exc:
        _log("notes", exc)
        return render("memory_home.html", request, groups=[], count=0, to_check=[], access_log=[], done=None,
                      error=f"Your notes couldn't load ({type(exc).__name__}). It's logged for Claude to fix; "
                            "nothing was lost.")
    groups = [(kind, label, [n for n in notes if n["kind"] == kind]) for kind, label in KINDS.items()]
    try:
        return render("memory_home.html", request, groups=groups, count=len(notes),
                      to_check=_quietly("imported notes to check", lambda: store.notes(to_check=True), []),
                      access_log=_quietly("the access log", store.access_log, []),
                      done=request.query_params.get("done"), error=request.query_params.get("error"))
    except Exception as exc:  # the page itself: say so plainly instead of a bare server error
        _log("the page", exc)
        return HTMLResponse(f"<!doctype html><title>Memory · Dieter</title><main><h1>Memory</h1><p>This page "
                            f"couldn't show ({type(exc).__name__}). It's logged for Claude to fix; your notes are "
                            f"safe. <a href=\"/\">Back to Today</a></p></main>", status_code=500)


def _learn_soon(store):
    from . import learn

    learn.current_user_start(store.db, store)


def _log(what, exc):
    from core import errors

    errors.record(f"/memory ({what})", exc)


def _quietly(what, fn, default=None):
    try:
        return fn()
    except Exception as exc:
        _log(what, exc)
        return default


@router.post("/memory/add")
@on_page
def memory_add(text: str = Form(""), kind: str = Form("about"), level: str = Form("standard")):
    try:
        note = connector.store().remember(text, kind, source="you", level=level)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Already remembered." if note.get("already") else "Saved.", anchor=f"#note-{note['id']}")


@router.post("/memory/export")
@on_page
def memory_export(unlock_token: str = Form("")):
    """Download his notes as a file. A tap in his browser (a form post; no chat or connector tool reaches this).
    Restricted notes come only with a live unlock grant from this browser."""
    store = connector.store()
    with_restricted = store.is_unlocked(unlock_token)
    data = export_notes(store, include_restricted=with_restricted)
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="dieter-memory.json"',
                                       "Cache-Control": "no-store"})


@router.get("/memory/import")
@on_page
def memory_import_form(request: Request):
    return render("memory_import.html", request, error=request.query_params.get("error"))


@router.post("/memory/import")
@on_page
async def memory_import_preview(request: Request, file: UploadFile = File(...)):
    """Step 1: what importing would do. Nothing is saved; the file's text rides along in the form to step 2."""
    data = await file.read(MAX_IMPORT_BYTES + 1)
    try:
        records = read_export(data)
    except Invalid as exc:
        return RedirectResponse(f"/memory/import?error={quote(str(exc))}", status_code=303)
    return _preview_page(request, data.decode("utf-8-sig", errors="replace"), records)


def _preview_page(request, text, records):
    planned = connector.store().preview(records)
    counts = {a: sum(1 for r in planned if r["action"] == a) for a in ("new", "to_check", "already", "deleted",
                                                                          "problem")}
    return render("memory_import.html", request, planned=planned, counts=counts, export_text=text)


@router.post("/memory/import/save")
@on_page
def memory_import_save(request: Request, export_text: str = Form("")):
    try:
        planned = connector.store().import_notes(read_export(export_text))
    except Invalid as exc:
        return RedirectResponse(f"/memory/import?error={quote(str(exc))}", status_code=303)
    added = sum(1 for r in planned if r["action"] == "new")
    waiting = sum(1 for r in planned if r["action"] == "to_check")
    message = f"Imported {added} note{'s' if added != 1 else ''}."
    if waiting:
        message += f" {waiting} wait{'s' if waiting == 1 else ''} for your check at the top."
    return back(message)


@router.post("/memory/{note_id}/keep")
@on_page
def memory_keep(note_id: int):
    try:
        connector.store().keep(note_id)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Kept. Dieter uses it from now on.", anchor=f"#note-{note_id}")


@router.post("/memory/{note_id}/edit")
@on_page
def memory_edit(note_id: int, text: str = Form(""), kind: str = Form(""), keep: str = Form(""), level: str = Form("")):
    try:
        connector.store().edit(note_id, text, kind or None, keep=bool(keep), level=level or None)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Changed.", anchor=f"#note-{note_id}")


@router.post("/memory/{note_id}/forget")
@on_page
def memory_forget(note_id: int):
    try:
        connector.store().forget(note_id, to_check=True)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Deleted. Dieter won't use it again.")


# Ask Dieter's Unlock button (core/shell/dock.html). JSON, his signed-in browser only.

@router.get("/memory/api/status")
def memory_status():
    with connector.access("page"):
        counts = connector.store().counts()
    return {"restricted": counts.get("restricted", 0), "minutes": UNLOCK_MINUTES}


@router.post("/memory/api/unlock")
def memory_unlock():
    if not crypto.available():
        return JSONResponse({"error": "Restricted notes can't be unlocked: the memory key isn't set up."},
                            status_code=409)
    with connector.access("page"):
        return connector.store().unlock()


@router.post("/memory/api/lock")
def memory_lock(payload: dict = Body(default={})):
    with connector.access("page"):
        connector.store().lock(payload.get("token"))
    return {"ok": True}
