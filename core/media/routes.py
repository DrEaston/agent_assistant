"""The Media pages (/media): pictures waiting for his OK, the ones he kept, and an upload form.

Only these pages keep or discard a picture (they need his signed-in session; the connector can't). The file itself
is served from /media/<id>/file to its owner only, never from the public /uploads folder.
"""

import re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ui
from database import reset_current_user_id, set_current_user_id

from . import connector
from .store import MAX_BYTES, MAX_VIDEO_BYTES, WAIT_DAYS, Invalid, who

APP = {"id": "media", "title": "Media", "nav_label": "Media", "accent": "today"}
STATUS_TONE = {"waiting": "info", "kept": "ok", "discarded": None}

router = APIRouter()
_api = {"authenticate": None}  # request -> user or None: Dieter's connector sign-in (a Bearer token), set by the site


def configure_api(authenticate):
    _api["authenticate"] = authenticate
_templates = ui.templates(Path(__file__).parent / "templates")
_templates.globals.update(who=who, tone=STATUS_TONE.get, wait_days=WAIT_DAYS)


def render(template, request, status_code=200, **context):
    context.setdefault("app", APP)
    context.setdefault("page_url", str(request.url.path))
    return HTMLResponse(_templates.get_template(template).render(**context), status_code=status_code)


def back(url, message=None, error=None):
    sep = "&" if "?" in url else "?"
    if message:
        url += f"{sep}done={quote(message)}"
    elif error:
        url += f"{sep}error={quote(error)}"
    return RedirectResponse(url, status_code=303)


def _notes(request):
    return {"done": request.query_params.get("done"), "error": request.query_params.get("error")}


@router.get("/media")
def media_home(request: Request):
    s = connector.store()
    return render("media_home.html", request, waiting=s.items("waiting"), kept=s.items("kept"), **_notes(request))


MAX_FILES = 10  # pictures taken in one upload


@router.post("/media/upload")
async def media_upload(request: Request, file: list[UploadFile] = File(...), title: str = Form(""),
                       source: str = Form("")):
    files = file[:MAX_FILES]
    skipped = len(file) - len(files)
    title = " ".join(title.split())
    store = connector.store()
    saved, duplicates, problems, last = 0, 0, [], None
    for n, f in enumerate(files, 1):
        data = await f.read(max(MAX_BYTES, MAX_VIDEO_BYTES) + 1)
        name = Path(f.filename or "").stem.replace("_", " ").strip()
        if len(files) == 1:
            this = title or name or "Picture"
        else:  # one title for several pictures: number them; no title: each keeps its own file name
            this = f"{title} {n}" if title else name or f"Picture {n}"
        try:
            item = store.add(data, this, "you", source=source, file_name=f.filename or "")
        except Invalid as exc:
            problems.append(f"{f.filename or 'a file'}: {exc}" if len(files) > 1 else str(exc))
            continue
        last = item
        if item.get("duplicate"):
            duplicates += 1
        else:
            saved += 1
    if len(files) == 1:
        if problems:
            return back("/media", error=problems[0])
        saved_msg = ("Saved. Tell Claude \"check Media\" to turn it into stills and animations."
                     if last["kind"] == "video" else "Saved.")
        return back(last["page"], message="Already here: this exact file was saved before." if duplicates
                    else saved_msg)
    parts = [f"Saved {saved} of {len(files)}."]
    if duplicates:
        parts.append(f"{duplicates} already here.")
    if skipped:
        parts.append(f"Only the first {MAX_FILES} were taken; send the other {skipped} again.")
    if problems:
        parts.append("Couldn't save " + "; ".join(problems) + ".")
    msg = " ".join(parts)
    return back("/media", error=msg) if not (saved or duplicates) else back("/media", message=msg)


@router.post("/media/keep-all")
def media_keep_all():
    s = connector.store()
    waiting = s.items("waiting")
    for item in waiting:
        s.keep(item["id"])
    return back("/media", message=f"Kept {len(waiting)} picture{'s' if len(waiting) != 1 else ''}.")


def _api_user(request):
    return _api["authenticate"](request) if _api["authenticate"] else None


def _unauthorized():
    return JSONResponse({"error": "Sign in to Dieter first (Bearer token from /oauth)."}, status_code=401,
                        headers={"WWW-Authenticate": "Bearer"})


@router.get("/media/api/videos")
def media_api_videos(request: Request):
    """Claude Code's Firefly intake: the videos he uploaded, and whether each has been taken in yet."""
    user = _api_user(request)
    if not user:
        return _unauthorized()
    token = set_current_user_id(user["id"])
    try:
        videos = connector.store().videos()
    finally:
        reset_current_user_id(token)
    return {"videos": [{k: v[k] for k in ("id", "title", "source", "file_name", "width", "height", "bytes",
                                         "created_at", "taken_in")} for v in videos]}


@router.get("/media/api/{media_id}/file")
def media_api_file(request: Request, media_id: str):
    """A kept file, for Claude Code (Bearer token)."""
    user = _api_user(request)
    if not user:
        return _unauthorized()
    token = set_current_user_id(user["id"])
    try:
        s = connector.store()
        if s.item(media_id)["status"] != "kept":
            return JSONResponse({"error": "Only kept files can be fetched."}, status_code=403)
        data, mime = s.read(media_id)
    except Invalid as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    finally:
        reset_current_user_id(token)
    return Response(data, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})


@router.post("/media/api/upload")
async def media_api_upload(request: Request, file: UploadFile = File(...), title: str = Form(""),
                           source: str = Form(""), prompt: str = Form(""), note: str = Form(""),
                           project_id: str = Form("")):
    """Claude Code's upload: signed in with a Bearer token from Dieter's own sign-in, like /mcp.
    Saved immediately as kept and optionally attached to a project."""
    user = _api_user(request)
    if not user:
        return _unauthorized()
    data = await file.read(MAX_BYTES + 1)
    token = set_current_user_id(user["id"])
    try:
        item = connector.store().add(data, title, "claude", note=note, prompt=prompt, source=source,
                                     file_name=file.filename or "", project_id=project_id or None)
    except Invalid as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        reset_current_user_id(token)
    out = {"id": item["id"], "status": item["status"], "duplicate": bool(item.get("duplicate")),
           "url": str(request.base_url).rstrip("/") + item["page"]}
    if item.get("project_id") is not None:
        out["project_id"] = item["project_id"]
        out["project_url"] = str(request.base_url).rstrip("/") + f"/projects/{item['project_id']}"
    return out


def _project_links(store, item_id):
    all_projects = [dict(r) for r in store.db.get_all_projects()]
    linked_ids = set(store.project_ids(item_id))
    linked = [p for p in all_projects if p["id"] in linked_ids]
    available = [p for p in all_projects if p["id"] not in linked_ids]
    return linked, available


@router.get("/media/{media_id}")
def media_item(request: Request, media_id: str):
    try:
        store = connector.store()
        item = store.item(media_id)
    except Invalid as exc:
        return render("media_home.html", request, status_code=404, waiting=[], kept=[], error=str(exc))
    made = store.made_from(item["id"]) if item["kind"] == "video" else []
    linked_projects, available_projects = _project_links(store, item["id"]) if item["status"] != "discarded" else ([], [])
    return render("media_item.html", request, item=item, made=made, linked_projects=linked_projects,
                  available_projects=available_projects, **_notes(request))


@router.post("/media/{media_id}/attach-project")
def media_attach_project(media_id: str, project_id: str = Form("")):
    try:
        connector.store().attach_to_project(media_id, project_id)
    except Invalid as exc:
        return back(f"/media/{quote(media_id)}", error=str(exc))
    return back(f"/media/{quote(media_id)}", message="Attached to project.")


@router.get("/media/{media_id}/file")
def media_file(request: Request, media_id: str):
    try:
        data, mime = connector.store().read(media_id)
    except Invalid:
        return Response(status_code=404)
    headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
    # Phones (Safari especially) only play a video if it can be fetched in pieces.
    wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", (request.headers.get("range") or "").strip())
    if wanted and (wanted[1] or wanted[2]):
        size = len(data)
        if wanted[1]:
            start, end = int(wanted[1]), min(int(wanted[2]) if wanted[2] else size - 1, size - 1)
        else:
            start, end = max(0, size - int(wanted[2])), size - 1
        if start >= size or start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        return Response(data[start:end + 1], status_code=206, media_type=mime,
                        headers={**headers, "Content-Range": f"bytes {start}-{end}/{size}"})
    return Response(data, media_type=mime, headers=headers)


@router.post("/media/{media_id}/keep")
def media_keep(media_id: str):
    try:
        connector.store().keep(media_id)
    except Invalid as exc:
        return back(f"/media/{quote(media_id)}", error=str(exc))
    return back(f"/media/{quote(media_id)}", message="Kept. ChatGPT and Claude can use it now.")


@router.post("/media/{media_id}/discard")
def media_discard(media_id: str):
    try:
        connector.store().discard(media_id)
    except Invalid as exc:
        return back(f"/media/{quote(media_id)}", error=str(exc))
    return back("/media", message="Discarded and deleted.")


@router.post("/media/{media_id}/social/{action}")
def media_social_approval(media_id: str, action: str):
    try:
        if action not in ("approve", "revoke"):
            raise Invalid("Choose approve or revoke.")
        connector.store().set_social_approval(media_id, action == "approve")
    except Invalid as exc:
        return back(f"/media/{quote(media_id)}", error=str(exc))
    message = "Approved for Social Studio." if action == "approve" else "Social Studio approval removed."
    return back(f"/media/{quote(media_id)}", message=message)
