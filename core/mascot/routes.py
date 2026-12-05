"""The animation lab (/media/lab): every clip lined up and checked, a viewer to watch clips and the joins between
them slowly, and (next) the player's states. Signed-in only, like the rest of Media."""

from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ui
from core.media import connector as media

from . import editor, lab, library
from .store import ClipStore, Invalid

APP = {"id": "media", "title": "Media", "nav_label": "Media", "accent": "today"}
router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_clips = {}


def clips():
    """The saved-clips store on Media's database (made on first use)."""
    db = media.store().db
    if _clips.get("db") is not db:
        _clips["db"], _clips["store"] = db, ClipStore(db)
    return _clips["store"]


def _public(built):
    return {k: v for k, v in built.items() if k != "sheets"}


@router.get("/media/lab")
def lab_page(request: Request):
    built = lab.build(media.store())
    problems = sum(1 for c in built["clips"] if c["problems"]) + sum(1 for j in built["joins"] if j["verdict"] == "jump")
    page = _templates.get_template("mascot_lab.html").render(
        app=APP, page_url="/media/lab", lab=_public(built), problems=problems,
        done=request.query_params.get("done"))
    return HTMLResponse(page)


@router.get("/media/lab/clips.json")
def lab_clips():
    return JSONResponse(_public(lab.build(media.store())))


@router.get("/media/lab/sheet/{name}/{page}.webp")
def lab_sheet(name: str, page: int):
    pages = lab.build(media.store())["sheets"].get(name) or []
    if not 0 <= page < len(pages):
        return Response(status_code=404)
    return Response(pages[page], media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/media/lab/rebuild")
def lab_rebuild():
    lab.forget()
    return RedirectResponse("/media/lab?done=Rebuilt+from+your+kept+pictures.", status_code=303)


@router.get("/media/lab/frames")
def frames_page(request: Request):
    built = library.build(media.store())
    page = _templates.get_template("mascot_frames.html").render(
        app=APP, page_url="/media/lab/frames", library=built, frame=request.query_params.get("frame", ""))
    return HTMLResponse(page)


@router.get("/media/lab/editor")
def editor_page(request: Request):
    built = library.build(media.store())
    presets = {}
    for name in editor.PRESETS:
        got = editor.preset(name, built)
        if got:
            presets[name] = {"title": got["title"], "mode": got["mode"], "steps": got["steps"], "missing": got["missing"]}
    page = _templates.get_template("mascot_editor.html").render(
        app=APP, page_url="/media/lab/editor", frames=editor.frames_of(built), presets=presets, modes=editor.MODES,
        saved=clips().list(), message=request.query_params.get("done", ""), error=request.query_params.get("error", ""))
    return HTMLResponse(page)


@router.get("/media/lab/editor/plan")
def editor_plan(steps: str = "", mode: str = "once"):
    return JSONResponse(editor.plan(editor.parse_steps(steps), mode))


def _back(**what):
    return RedirectResponse("/media/lab/editor?" + urlencode(what), status_code=303)


@router.post("/media/lab/editor/save")
def editor_save(name: str = Form(""), mode: str = Form("once"), steps: str = Form(""), clip_id: str = Form("")):
    try:
        clip = clips().save(name, mode, editor.parse_steps(steps), clip_id or None)
    except Invalid as exc:
        return _back(error=str(exc))
    return _back(done=f"Saved {clip['name']}.", open=clip["id"])


@router.post("/media/lab/editor/delete")
def editor_delete(clip_id: str = Form("")):
    clips().delete(clip_id)
    return _back(done="Deleted that clip.")
