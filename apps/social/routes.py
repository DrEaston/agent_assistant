from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from core import ui
from core.sourced_drafts import DraftValidationError
from core.media import connector as media_connector
from core.media.store import Invalid
from core.social_graphics import render_claim_graphic
from database import get_current_user_id

from .manifest import APP
from .clock import local_zone
from .store import SocialStore
from .generation import WeeklyDraftService
from .sources import WeeklyCandidates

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
    user_id = get_current_user_id()
    drafts = _store().queue(user_id)
    media = media_connector.store()
    photos = media.social_items()
    eligible = {photo["id"] for photo in photos}
    for draft in drafts:
        created = datetime.fromisoformat(draft["created_at"]).replace(tzinfo=timezone.utc)
        draft["date"] = created.astimezone(local_zone()).strftime("%b %d, %Y")
        draft["previews"] = []
        for asset in draft["assets"]:
            if asset["asset_kind"] == "graphic":
                try:
                    if media.item(asset["media_id"])["status"] != "kept":
                        continue
                except Invalid:
                    continue
            elif asset["media_id"] not in eligible:
                continue
            draft["previews"].append(asset)
        for claim in draft["claims"]:
            if claim["source_kind"] == "studio" and claim["source_url"].startswith("/studio/"):
                claim["source_url"] = claim["source_url"].replace("/studio/", "/apps/issues/", 1)
    return HTMLResponse(_templates.get_template("social_queue.html").render(
        request=request, app=APP, page_url=BASE, drafts=drafts,
        skips=[s for s in _store().skips(user_id) if s["week"] == _store().week_key()],
        styles=_store().style_preferences(user_id), photos=photos, saved=bool(saved)))


@router.post(BASE + "/draft-week")
def draft_week(request: Request):
    _admin(request)
    _draft_service().run(get_current_user_id())
    return RedirectResponse(BASE + "?saved=1", status_code=303)


@router.post(BASE + "/style")
def style(request: Request, preference: str = Form(...), previous: str | None = Form(None)):
    _admin(request)
    try:
        _store().add_style_preference(get_current_user_id(), preference, previous)
    except DraftValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(BASE + "?saved=1", status_code=303)


def tick(user_id):
    """Hourly notification tick: idempotently make this week's safe slots."""
    return _draft_service().run(user_id)


def _draft_service():
    from core.notify import routes as notify_routes
    return WeeklyDraftService(
        _store(), candidates=WeeklyCandidates(_store().db), notify=notify_routes.store()
    )


@router.post(BASE + "/{draft_id}/save")
def save(request: Request, draft_id: int, caption: str = Form(...)):
    _admin(request)
    try:
        _store().edit(get_current_user_id(), draft_id, caption)
    except DraftValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(BASE + f"?saved=1#post-{draft_id}", status_code=303)


@router.get(BASE + "/{draft_id}/approved")
def approved_caption(request: Request, draft_id: int):
    """Re-check the current owner's approval before a stale tab can copy."""
    _admin(request)
    draft = _store().get(get_current_user_id(), draft_id)
    if not draft or draft["status"] not in ("approved", "copied"):
        raise HTTPException(409, "Review the latest draft before copying.")
    return PlainTextResponse(draft["caption"], headers={"Cache-Control": "no-store"})


@router.post(BASE + "/{draft_id}/review/{action}")
def act(request: Request, draft_id: int, action: str):
    _admin(request)
    try:
        draft = _store().transition(get_current_user_id(), draft_id, action)
    except DraftValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    if action == "copy":
        return PlainTextResponse(draft["caption"])
    return RedirectResponse(BASE + "?saved=1" + (f"#post-{draft_id}" if action != "reject" else ""), status_code=303)


@router.post(BASE + "/{draft_id}/photo")
def attach_photo(request: Request, draft_id: int, media_id: str = Form(...), alt_text: str = Form(...)):
    _admin(request)
    eligible = {item["id"] for item in media_connector.store().social_items()}
    if media_id not in eligible:
        raise HTTPException(400, "That picture is not approved for Social Studio.")
    _store().attach_media(get_current_user_id(), draft_id, media_id, alt_text)
    return RedirectResponse(BASE + f"?saved=1#post-{draft_id}", status_code=303)


@router.post(BASE + "/{draft_id}/graphic")
def create_graphic(request: Request, draft_id: int):
    _admin(request)
    user_id = get_current_user_id()
    draft = _store().get(user_id, draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found.")
    facts = [claim["claim_text"] for claim in draft["claims"]]
    provenance = "; ".join(f"{claim['claim_text']} ({claim['source_url']})" for claim in draft["claims"])
    title = draft["kind_label"]
    item = media_connector.store().add(render_claim_graphic(title, facts), f"{title} graphic", "you",
                                       note="Simple Social Studio graphic. " + provenance,
                                       source=f"Social Studio draft {draft_id}", file_name=f"social-{draft_id}.png")
    alt_text = f"{title}: " + "; ".join(facts[:2])
    _store().attach_media(user_id, draft_id, item["id"], alt_text, "graphic")
    return RedirectResponse(BASE + f"?saved=1#post-{draft_id}", status_code=303)
