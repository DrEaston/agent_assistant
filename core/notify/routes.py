"""/notifications: everything waiting on him, and what he finished or dismissed lately, plus push to his phone.
The dock's count reads /notifications/api/count. One person's items only.

Also the clock: Cloud Scheduler calls /cron/notify-tick every hour with DIETER_CRON_TOKEN in X-Dieter-Cron (no
sign-in; docs/cloud_run_deployment.md). For each person with push on it runs the apps' ticks (core/notify/store.py
add_tick), then sends whatever push is due (quiet hours wait for the morning).
"""

import hmac
import os
from pathlib import Path

from fastapi import APIRouter, Body, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core import ui
from database import get_current_user_id, reset_current_user_id, set_current_user_id

from . import push as push_module
from .store import NotifyStore, clock_ticks, ticks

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
    store().reconcile_open(get_current_user_id())
    return store().for_you(get_current_user_id(), admin=bool(_state["is_admin"](request)))


@router.get("/notifications")
def notifications_page(request: Request):
    user = get_current_user_id()
    context = {"app": APP, "page_url": "/notifications", "items": for_you(request), "recent": store().recent(user),
               "done": request.query_params.get("done"),
               "push": {"available": push_module.available(), "devices": push().devices(user)}}
    return HTMLResponse(_templates.get_template("notifications.html").render(**context))


@router.get("/apps/assistant/for-you")
def assistant_for_you_page():
    """Keep the Assistant-shaped For you link usable in notifications and saved shortcuts."""
    return RedirectResponse("/notifications", status_code=307)


@router.post("/notifications/{item_id}/dismiss")
def notifications_dismiss(item_id: int, request: Request):
    store().dismiss(get_current_user_id(), item_id)
    back = request.headers.get("referer") or "/notifications"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/notifications", status_code=303)


@router.post("/notifications/{item_id}/answer")
def notifications_answer(item_id: int, request: Request, choice: str = Form("")):
    store().answer(get_current_user_id(), item_id, choice)
    back = request.headers.get("referer") or "/notifications"
    return RedirectResponse(back if back.startswith(str(request.base_url)) else "/notifications", status_code=303)


@router.get("/notifications/api/count")
def notifications_count(request: Request):
    return {"count": len(for_you(request))}


@router.get("/notifications/api/push-key")
def notifications_push_key():
    if not push_module.available():
        return JSONResponse({"error": "Push isn't set up on this Deeter yet."}, status_code=404)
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
    sent = push().send(get_current_user_id(), "Deeter", "Notifications are on. This is what they'll look like.",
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
    store().reconcile_open()
    for app, fn in clock_ticks():
        try:
            fn()
        except Exception as exc:  # one app's trouble never stops notifications
            print(f"Warning: {app} clock tick failed: {exc!r}")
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
SERVICE_WORKER_CLICK_CONTRACT = (
    'self.clients.openWindow(target)',
    'c.navigate(target)',
    'includeUncontrolled: true',
)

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
// Tapping opens the thing the notification is about. Open the page straight away with the tap's permission:
// focusing an old tab first spends that permission, and if the old tab then won't navigate (asleep, or not
// controlled by this worker) Chrome is left showing the old page (Dec 9, #106). A tab already on that page is reused.
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const same = wins.find((c) => c.url === target);
    if (same) {
      try {
        return await Promise.race([
          same.focus(),
          new Promise((_, reject) => setTimeout(() => reject(new Error("focus timeout")), 1500)),
        ]);
      } catch (e) { /* rejected or stalled focus: fall through and open it */ }
    }
    try {
      const opened = await self.clients.openWindow(target);
      if (opened) return opened;
    } catch (e) { /* no permission left: try moving an existing tab instead */ }
    const mine = await self.clients.matchAll({ type: "window" });
    for (const c of mine) {
      try { const moved = await c.navigate(target); if (moved) return moved; } catch (e) { /* try the next one */ }
    }
  })());
});"""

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
