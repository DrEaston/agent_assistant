"""/notifications: everything waiting on him, and what he finished or dismissed lately. The dock's count reads
/notifications/api/count. One person's items only."""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from core import ui
from database import get_current_user_id

from .store import NotifyStore

APP = {"id": "notifications", "title": "For you", "nav_label": "For you", "accent": "today"}

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_state = {"store": None, "is_admin": lambda request: False, "push": None}


def configure(db, is_admin=None):
    _state["store"] = NotifyStore(db)
    if is_admin:
        _state["is_admin"] = is_admin


def store():
    return _state["store"]


def for_you(request):
    """Everything waiting on the signed-in person (for Today and this page)."""
    return store().for_you(get_current_user_id(), admin=bool(_state["is_admin"](request)))


@router.get("/notifications")
def notifications_page(request: Request):
    user = get_current_user_id()
    context = {"app": APP, "page_url": "/notifications", "items": for_you(request), "recent": store().recent(user),
               "done": request.query_params.get("done")}
    if _state["push"]:
        context["push"] = _state["push"](request)
    return HTMLResponse(_templates.get_template("notifications.html").render(**context))


@router.post("/notifications/{item_id}/dismiss")
def notifications_dismiss(item_id: int, request: Request):
    store().dismiss(get_current_user_id(), item_id)
    back = request.headers.get("referer") or "/notifications"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/notifications", status_code=303)


@router.get("/notifications/api/count")
def notifications_count(request: Request):
    return {"count": len(for_you(request))}
