"""/notifications: everything waiting on him, and what he finished or dismissed lately, plus push to his phone.
The dock's count reads /notifications/api/count. One person's items only.

Also the clock: Cloud Scheduler calls /cron/notify-tick every hour with DIETER_CRON_TOKEN in X-Dieter-Cron (no
sign-in; docs/cloud_run_deployment.md). For each person with push on it runs the apps' ticks (core/notify/store.py
add_tick), then sends whatever push is due (quiet hours wait for the morning).
"""

import hmac
import os
from pathlib import Path

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ui
from database import get_current_user_id, reset_current_user_id, set_current_user_id

from . import push as push_module
from .store import NotifyStore, ticks

APP = {"id": "notifications", "title": "For you", "nav_label": "For you", "accent": "today"}
CRON_HEADER = "X-Dieter-Cron"

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_state = {"store": None, "push": None, "is_admin": lambda request: False}


def configure(db, is_admin=None, sender=None):
    _state["store"] = NotifyStore(db)
    _state["push"] = push_module.Push(db, _state["store"], sender=sender)
    _state["store"].after_post = _state["push"].soon
    if is_admin:
        _state["is_admin"] = is_admin


def store():
    return _state["store"]


def push():
    return _state["push"]


def for_you(request):
    """Everything waiting on the signed-in person (for Today and this page). Also tidies, in the background, items
    that are no longer true (e.g. a pull request merged since), so the next look is current."""
    from .store import refresh

    refresh(get_current_user_id())
    return store().for_you(get_current_user_id(), admin=bool(_state["is_admin"](request)))


@router.get("/notifications")
def notifications_page(request: Request):
    user = get_current_user_id()
    context = {"app": APP, "page_url": "/notifications", "items": for_you(request), "recent": store().recent(user),
               "done": request.query_params.get("done"),
               "push": {"available": push_module.available(), "devices": push().devices(user)}}
    return HTMLResponse(_templates.get_template("notifications.html").render(**context))


@router.post("/notifications/{item_id}/dismiss")
def notifications_dismiss(item_id: int, request: Request):
    store().dismiss(get_current_user_id(), item_id)
    back = request.headers.get("referer") or "/notifications"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/notifications", status_code=303)


@router.get("/notifications/api/count")
def notifications_count(request: Request):
    return {"count": len(for_you(request))}


@router.get("/notifications/api/push-key")
def notifications_push_key():
    if not push_module.available():
        return JSONResponse({"error": "Push isn't set up on this Dieter yet."}, status_code=404)
    return {"public_key": push_module.public_key()}


@router.post("/notifications/api/subscribe")
def notifications_subscribe(payload: dict = Body(default={})):
    try:
        push().subscribe(get_current_user_id(), payload.get("subscription"), payload.get("device") or "")
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True}


@router.post("/notifications/api/unsubscribe")
def notifications_unsubscribe(payload: dict = Body(default={})):
    push().unsubscribe(get_current_user_id(), str(payload.get("endpoint") or ""))
    return {"ok": True}


@router.post("/notifications/api/test")
def notifications_test():
    sent = push().send(get_current_user_id(), "Dieter", "Notifications are on. This is what they'll look like.",
                       "/notifications", tag="test")
    return {"sent": sent}


@router.post("/cron/notify-tick")
def notify_tick(request: Request):
    expected = os.getenv("DIETER_CRON_TOKEN") or ""
    given = request.headers.get(CRON_HEADER) or ""
    if not expected or not hmac.compare_digest(expected, given):
        return JSONResponse({"detail": "Not allowed."}, status_code=401)
    return run_tick()


def run_tick():
    """Every person with push on: the apps' ticks, then the pushes that are due."""
    ran = 0
    for user_id in push().users():
        token = set_current_user_id(user_id)
        try:
            for app, fn in ticks():
                try:
                    fn(user_id)
                except Exception as exc:  # one app's trouble never stops the rest
                    print(f"Warning: {app} tick failed: {exc!r}")
            ran += 1
        finally:
            reset_current_user_id(token)
    return {"people": ran, "pushed": push().send_due()}


# The service worker shows pushes (and opens the page when one's tapped); it has to come from the site's root.
SERVICE_WORKER = """// Dieter's service worker: shows push notifications; tapping one opens the page it's about.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { title: "Dieter", body: event.data && event.data.text() }; }
  event.waitUntil(self.registration.showNotification(data.title || "Dieter", {
    body: data.body || "", tag: data.tag || undefined, data: { url: data.url || "/" },
    icon: "/static/ui/dieter-icon.svg", badge: "/static/ui/dieter-icon.svg",
  }));
});
// Tapping opens the thing the notification is about. Focus an existing Dieter tab before navigating it so Chrome
// wakes a sleeping tab while the click still has user activation. If there is no tab, open one immediately.
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (!wins.length) return self.clients.openWindow(target);
    const w = wins[0];
    try {
      await w.focus();
      await Promise.race([
        w.navigate(target),
        new Promise((_, reject) => setTimeout(() => reject(new Error("navigate timeout")), 1500)),
      ]);
      return w;
    } catch (e) {
      // Android can reject focus() for an existing Chrome client. Keep this inside the click promise so
      // openWindow still gets the notification tap's user activation instead of silently doing nothing.
      return self.clients.openWindow(target);
    }
  })());
});
"""

MANIFEST = {"name": "Dieter", "short_name": "Dieter", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#141518", "theme_color": "#141518",
            "icons": [{"src": "/static/ui/dieter-icon.svg", "sizes": "any", "type": "image/svg+xml",
                       "purpose": "any maskable"}]}


@router.get("/sw.js")
def service_worker():
    return Response(SERVICE_WORKER, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@router.get("/manifest.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")
