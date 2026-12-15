from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from core import ui
from core.sourced_drafts import DraftValidationError
from database import get_current_user_id

from .manifest import APP
from .store import SocialStore

router = APIRouter()
BASE = "/apps/social"
_templates = ui.templates(Path(__file__).parent / "templates")
_state = {"store": None, "require_admin": None}


def configure(database, require_admin):
    _state.update(store=SocialStore(database), require_admin=require_admin)


def _admin(request):
    _state["require_admin"](request)


def _store():
    if not _state["store"]:
        raise RuntimeError("Social Studio is not configured")
    return _state["store"]


@router.get(BASE, response_class=HTMLResponse)
def queue(request: Request, saved: int = 0):
    _admin(request)
    drafts = _store().queue(get_current_user_id())
    return HTMLResponse(_templates.get_template("social_queue.html").render(
        request=request, app=APP, page_url=BASE, drafts=drafts, saved=bool(saved)))


@router.post(BASE + "/draft-week")
def draft_week(request: Request):
    _admin(request)
    _store().create_fixture_week(get_current_user_id())
    return RedirectResponse(BASE + "?saved=1", status_code=303)


@router.post(BASE + "/{draft_id}/save")
def save(request: Request, draft_id: int, caption: str = Form(...)):
    _admin(request)
    try:
        _store().edit(get_current_user_id(), draft_id, caption)
    except DraftValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(BASE + "?saved=1", status_code=303)


@router.post(BASE + "/{draft_id}/{action}")
def act(request: Request, draft_id: int, action: str):
    _admin(request)
    try:
        draft = _store().transition(get_current_user_id(), draft_id, action)
    except DraftValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    if action == "copy":
        return PlainTextResponse(draft["caption"])
    return RedirectResponse(BASE + "?saved=1", status_code=303)
