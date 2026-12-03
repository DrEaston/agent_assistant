"""The Memory page (/memory): everything Dieter remembers about the signed-in person; edit, delete or add a note.

Only that person's notes, always: a coach who can see their Trainer pages never sees this. Plain form posts that
redirect back.
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from core import ui

from . import connector
from .store import KINDS, MAX_TEXT, Invalid

APP = {"id": "memory", "title": "Memory", "nav_label": "Memory", "accent": "today"}

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_templates.globals.update(kinds=KINDS, max_text=MAX_TEXT)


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
def memory_home(request: Request):
    notes = connector.store().notes()
    groups = [(kind, label, [n for n in notes if n["kind"] == kind]) for kind, label in KINDS.items()]
    return render("memory_home.html", request, groups=groups, count=len(notes),
                  done=request.query_params.get("done"), error=request.query_params.get("error"))


@router.post("/memory/add")
def memory_add(text: str = Form(""), kind: str = Form("about")):
    try:
        note = connector.store().remember(text, kind, source="you")
    except Invalid as exc:
        return back(error=str(exc))
    return back("Already remembered." if note.get("already") else "Saved.", anchor=f"#note-{note['id']}")


@router.post("/memory/{note_id}/edit")
def memory_edit(note_id: int, text: str = Form(""), kind: str = Form("")):
    try:
        connector.store().edit(note_id, text, kind or None)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Changed.", anchor=f"#note-{note_id}")


@router.post("/memory/{note_id}/forget")
def memory_forget(note_id: int):
    try:
        connector.store().forget(note_id)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Deleted. Dieter won't use it again.")
