"""Unpublished product-site preview; never mounted in the live application."""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from core import ui

PREFIX = "/product-preview"
NOINDEX = "noindex, nofollow, noarchive"
router = APIRouter(prefix=PREFIX)
templates = ui.templates(Path(__file__).parent / "templates")

PAGES = {
    "home": {"title": "Deeter", "kicker": "A product-site preview", "lead": "A personal assistant that keeps everyday work, meals, training, and decisions in one place.", "features": (
        ("Kitchen", "Plan meals, keep recipes, and turn the week into a practical shopping list.", "kitchen"),
        ("Trainer", "Understand the work inside each run and build training around the athlete.", "trainer"),
        ("Studio", "Turn a problem or idea into a traceable plan and a tested change.", "studio"),)},
    "kitchen": {"title": "Deeter Kitchen", "kicker": "Meals that make it to the table", "lead": "Keep household recipes, plan the week, and build shopping lists from what you actually intend to cook.", "features": (
        ("Recipes together", "Save recipes, organize cookbooks, and share selected recipes without exposing the household.", None),
        ("A usable week", "Put meals on the plan and carry their ingredients into one shopping list.", None),
        ("Cook with context", "Keep notes, bakes, and practical adjustments alongside the recipe.", None),),
        "cta": ("Request Kitchen access", "/kitchen/signup"), "note": "Kitchen is available through the current invitation and signup process."},
    "trainer": {"title": "Deeter Trainer", "kicker": "See the work inside the miles", "lead": "Read runs second by second, track speed development, and connect training decisions to the athlete's own history.", "features": (
        ("Every fast segment", "See reps, strides, races, and threshold work instead of only weekly mileage.", None),
        ("Training over time", "Follow speed load, workout history, recovery context, shoes, and planned sessions.", None),
        ("Coach and athlete", "A coach can prescribe workouts while each athlete keeps an individual training view.", None),),
        "cta": ("Log in to Trainer", "/login?next=/apps/trainer"), "note": "New Trainer accounts are invitation-only."},
    "studio": {"title": "Deeter Studio", "kicker": "Preview in development", "lead": "A proposed standalone way to report a problem, agree on a plan, and follow a tested change through completion.", "features": (
        ("Start with the outcome", "Capture what should change and how someone will know it works.", None),
        ("Keep decisions visible", "Plans, questions, progress, and verification stay attached to the work.", None),
        ("Ship with evidence", "Code changes use tests, review, deployment checks, and a clear completion note.", None),),
        "note": "Standalone Studio is a private pilot in development and is not open for access."},
}


def enabled(synthetic_preview, environ=None):
    """Only an explicitly enabled, already-validated synthetic preview may mount this router."""
    env = os.environ if environ is None else environ
    requested = env.get("PUBLIC_SITE_PREVIEW", "").strip().lower() in {"1", "true", "yes"}
    if requested and not synthetic_preview:
        raise RuntimeError("PUBLIC_SITE_PREVIEW requires a validated synthetic preview")
    return requested and synthetic_preview


def _response(request, page):
    body = templates.get_template("public_site.html").render(
        request=request, page=page, content=PAGES[page], prefix=PREFIX, noindex=NOINDEX)
    return HTMLResponse(body, headers={"X-Robots-Tag": NOINDEX})


@router.get("/")
def home(request: Request):
    return _response(request, "home")


@router.get("/{page}")
def product(request: Request, page: str):
    if page not in {"kitchen", "trainer", "studio"}:
        raise HTTPException(status_code=404)
    return _response(request, page)
