"""The Memory page (/memory): everything Dieter remembers about the signed-in person; edit, delete or add a note.

Only that person's notes, always: a coach who can see their Trainer pages never sees this. Plain form posts that
redirect back.
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from core import ui

from . import connector
from .store import KINDS, MAX_IMPORT_BYTES, MAX_TEXT, Invalid, read_export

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
                  to_check=connector.store().notes(to_check=True),
                  done=request.query_params.get("done"), error=request.query_params.get("error"))


@router.post("/memory/add")
def memory_add(text: str = Form(""), kind: str = Form("about")):
    try:
        note = connector.store().remember(text, kind, source="you")
    except Invalid as exc:
        return back(error=str(exc))
    return back("Already remembered." if note.get("already") else "Saved.", anchor=f"#note-{note['id']}")


@router.get("/memory/import")
def memory_import_form(request: Request):
    return render("memory_import.html", request, error=request.query_params.get("error"))


@router.post("/memory/import")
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
def memory_keep(note_id: int):
    try:
        connector.store().keep(note_id)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Kept. Dieter uses it from now on.", anchor=f"#note-{note_id}")


@router.post("/memory/{note_id}/edit")
def memory_edit(note_id: int, text: str = Form(""), kind: str = Form(""), keep: str = Form("")):
    try:
        connector.store().edit(note_id, text, kind or None, keep=bool(keep))
    except Invalid as exc:
        return back(error=str(exc))
    return back("Changed.", anchor=f"#note-{note_id}")


@router.post("/memory/{note_id}/forget")
def memory_forget(note_id: int):
    try:
        connector.store().forget(note_id, to_check=True)
    except Invalid as exc:
        return back(error=str(exc))
    return back("Deleted. Dieter won't use it again.")
