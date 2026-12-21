"""Deeter's public product site and its isolated preview."""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from core import ui

PREFIX = "/product-preview"
PUBLISHED_PREFIX = "/_public-site"
PUBLIC_HOSTS = frozenset({"deeter.ai", "www.deeter.ai"})
PUBLIC_PATHS = {"/": "home", "/kitchen": "kitchen", "/trainer": "trainer", "/studio": "studio"}
NOINDEX = "noindex, nofollow, noarchive"
router = APIRouter(prefix=PREFIX)
published_router = APIRouter(prefix=PUBLISHED_PREFIX, include_in_schema=False)
templates = ui.templates(Path(__file__).parent / "templates")

PAGES = {
    "home": {"title": "All the deets. One place to put them.", "kicker": "Deeter", "lead": "Deeter keeps your recipes, training, and projects organized, and gives AI a shared place to help you plan, follow through, and pick up where you left off.", "features": (
        ("Kitchen", "Save the recipes you actually cook, turn a meal plan into a shopping list, and share a favorite recipe with the people you choose.", "kitchen"),
        ("Studio", "Give AI a list without losing track of it. See what is running, blocked, queued, and done across conversations.", "studio"),
        ("Trainer", "See the work inside every run, from the whole effort down to each fast split, and follow progress over time.", "trainer"),),
        "memory": ("Give AI a memory it can check", "Deeter keeps your saved preferences, project notes, and decisions together. Connected AI can check what you already decided, ground its answers in that context, and ask when something is missing. Less repeating yourself. Less guesswork.")},
    "kitchen": {"title": "Deeter Kitchen", "kicker": "Meals that make it to the table", "lead": "Keep household recipes, plan the week, and build shopping lists from what you actually intend to cook.", "features": (
        ("Recipes together", "Save recipes, organize cookbooks, and share selected recipes without exposing the household.", None),
        ("A usable week", "Put meals on the plan and carry their ingredients into one shopping list.", None),
        ("Cook with context", "Keep notes, bakes, and practical adjustments alongside the recipe.", None),),
        "cta": ("Sign up for Kitchen", "/kitchen/signup"), "note": "Kitchen signup is available from a standard recipe link or this page."},
    "trainer": {"title": "Deeter Trainer", "kicker": "See the work inside the miles", "lead": "Read runs second by second, track speed development, and connect training decisions to the athlete's own history.", "features": (
        ("Every fast segment", "See reps, strides, races, and threshold work instead of only weekly mileage.", None),
        ("Training over time", "Follow speed load, workout history, recovery context, shoes, and planned sessions.", None),
        ("Coach and athlete", "A coach can prescribe workouts while each athlete keeps an individual training view.", None),),
        "cta": ("Log in to Trainer", "/login?next=/apps/trainer"), "note": "New Trainer accounts are invitation-only."},
    "studio": {"title": "Deeter Studio", "kicker": "Preview in development", "lead": "Keep AI on track when a conversation has more requests than it can finish at once.", "features": (
        ("Keep every request", "Studio records each request so the next one does not bury the last.", None),
        ("Queue the work", "Work starts in the right order when an AI has room, with blockers and decisions kept visible.", None),
        ("Pick up later", "See what is running, blocked, and done, with a record the next conversation can check.", None),),
        "note": "Standalone Studio is a private pilot in development and is not open for access."},
}


def enabled(synthetic_preview, environ=None):
    """Only an explicitly enabled, already-validated synthetic preview may mount this router."""
    env = os.environ if environ is None else environ
    requested = env.get("PUBLIC_SITE_PREVIEW", "").strip().lower() in {"1", "true", "yes"}
    if requested and not synthetic_preview:
        raise RuntimeError("PUBLIC_SITE_PREVIEW requires a validated synthetic preview")
    return requested and synthetic_preview


def published_target(host, path, method="GET", authenticated=False):
    """Return the internal product path only for signed-out reads on Deeter's new host."""
    hostname = host.split(":", 1)[0].rstrip(".").lower()
    page = PUBLIC_PATHS.get(path.rstrip("/") or "/")
    if hostname not in PUBLIC_HOSTS or page is None or method not in {"GET", "HEAD"} or authenticated:
        return None
    suffix = "/" if page == "home" else f"/{page}"
    return PUBLISHED_PREFIX + suffix


def _response(request, page, preview=True):
    body = templates.get_template("public_site.html").render(
        request=request, page=page, content=PAGES[page], prefix=PREFIX if preview else "",
        noindex=NOINDEX if preview else None, preview=preview)
    headers = {"X-Robots-Tag": NOINDEX} if preview else None
    return HTMLResponse(body, headers=headers)


@router.get("/")
def home(request: Request):
    return _response(request, "home")


@router.get("/{page}")
def product(request: Request, page: str):
    if page not in {"kitchen", "trainer", "studio"}:
        raise HTTPException(status_code=404)
    return _response(request, page)


@published_router.get("/")
def published_home(request: Request):
    return _response(request, "home", preview=False)


@published_router.get("/{page}")
def published_product(request: Request, page: str):
    if page not in {"kitchen", "trainer", "studio"}:
        raise HTTPException(status_code=404)
    return _response(request, page, preview=False)
