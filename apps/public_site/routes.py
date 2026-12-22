"""Deeter's public product site and its isolated preview."""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from core import ui

PREFIX = "/product-preview"
PUBLISHED_PREFIX = "/_public-site"
PUBLIC_HOSTS = frozenset({"deeter.ai", "www.deeter.ai"})
PUBLIC_PATHS = {
    "/": "home", "/kitchen": "kitchen", "/trainer": "trainer",
    "/studio": "studio", "/privacy": "privacy",
}
NOINDEX = "noindex, nofollow, noarchive"
router = APIRouter(prefix=PREFIX)
published_router = APIRouter(prefix=PUBLISHED_PREFIX, include_in_schema=False)
templates = ui.templates(Path(__file__).parent / "templates")


def _pace_per_mile(seconds, miles):
    pace_seconds = round(seconds / miles)
    return f"{pace_seconds // 60}:{pace_seconds % 60:02d}/mi"


_STRIDE_INPUTS = (
    (20, 0.09, "M112 67 C118 54 129 45 143 42"),
    (21, 0.09, "M164 47 C178 54 181 69 190 77"),
    (19, 0.09, "M219 78 C235 76 250 75 263 82"),
    (20, 0.10, "M290 103 C299 116 296 132 287 143"),
    (19, 0.10, "M258 160 C241 166 221 160 207 155"),
    (18, 0.10, "M174 157 C155 161 136 170 119 174"),
)

TRAINER_DEMO = {
    "title": "Easy Run + 6 Strides",
    "subtitle": "Saturday morning · 1 Hz GPS",
    "distance": "5.31",
    "time": "44:36",
    "pace": "8:24",
    "speed_points": 168,
    "weekly_speed_load": 195,
    "weekly_speed_limit": 760,
    "weekly_speed_pct": 26,
    "threshold_pace": "6:04",
    "route_path": "M68 180 C62 132 92 123 81 82 S127 20 171 43 S165 89 213 80 S293 72 294 120 S244 167 199 153 S129 181 68 180",
    "strides": tuple(
        {"number": number, "seconds": seconds, "duration": f"0:{seconds:02d}",
         "miles": miles, "distance": f"{miles:.2f} mi", "pace": _pace_per_mile(seconds, miles),
         "route_path": route_path}
        for number, (seconds, miles, route_path) in enumerate(_STRIDE_INPUTS, 1)
    ),
}

KITCHEN_DEMO = {
    "title": "Blistered Tomato & Basil Pasta",
    "eyebrow": "Weeknight favorite",
    "summary": "Sweet charred cherry tomatoes, smashed garlic, olive oil, and torn basil — dinner in 30 minutes.",
    "stats": (("Prep", "10 min"), ("Cook", "20 min"), ("Aisles", "2")),
    "ingredients": (
        ("Cherry tomatoes", "1 pint", "2 pints", "Produce"),
        ("Fresh basil", "1 handful", "2 handfuls", "Produce"),
        ("Garlic cloves", "3 cloves", "6 cloves", "Produce"),
        ("Rigatoni", "8 oz", "16 oz", "Pantry"),
        ("Olive oil & flaky salt", "2 tbsp", "4 tbsp", "Pantry"),
    ),
    "notes": (
        ("Maya's fork", "Added lemon zest + red pepper flakes and saved her own copy."),
        ("Jon's tip", "Roast at 425°F for 22 min so the skins burst without drying out."),
    ),
}

STUDIO_DEMO = {
    "ranges": (
        ("2h", "Last 2 h", False),
        ("6h", "Last 6 h", True),
        ("24h", "Today", False),
    ),
    "lanes": (
        ("Agent lane 1", (("shipped", "b1", "#104"),)),
        ("Agent lane 2", (("checked", "b2", "#105"), ("shipped", "b3", "#108"))),
        ("Decision gate", (("asked", "b4", "#109"),)),
        ("Agent lane 3", (("shipped", "b5", "#110"), ("checked", "b6", "#112"))),
        ("Agent lane 4", (("shipped", "b7", "#113"), ("shipped", "b8", "#115"))),
    ),
    "decision": {
        "report": "#109",
        "question": "Ready to enable daily shopping-list reminders?",
        "recommended": "Enable morning digest",
        "alt": "Keep manual only",
    },
}

HOME_PILLARS = (
    ("One shared memory", "MCP-connected context",
     "Hook up ChatGPT, Claude, or Gemini via MCP so your AI already knows your recipes, training history, and active projects."),
    ("Real actions, zero guesswork", "Built for phones & desktops",
     "Log a run, build an aisle-sorted grocery list, or queue a code build in one tap — every change stays transparent and reversible."),
    ("Private by default", "Share only what you pick",
     "Keep your personal life locked down while sharing a single recipe link, run card, or note with friends whenever you want."),
)

PAGES = {
    "home": {
        "title": "Your life, connected.",
        "kicker": "Deeter",
        "lead": "One place for what you cook, how you train, and what you build — wired straight into your AI so it picks up right where you left off.",
        "features": (
            ("Trainer", "Understand every stride, split, and threshold gain inside your miles — and adapt your training to how your body actually responds.", "trainer"),
            ("Kitchen", "Snap recipe cards, plan the week, share favorite links with friends, and check off one aisle-sorted shopping list.", "kitchen"),
            ("Studio", "Drop in ideas from your phone, let AI agents plan, code, test, and ship in parallel, and tap in only when a real decision needs you.", "studio"),
        ),
        "cta": ("Try Kitchen free", "/kitchen/signup"),
        "secondary_cta": ("Explore the demos", "#demos"),
        "note": "Kitchen is open now · Trainer is invite-only · Studio is a private pilot",
        "memory": (
            "A shared memory you actually control",
            "Stop re-explaining your week to every new chat window. Deeter keeps your preferences, recipes, workouts, and decisions in one structured home — so any connected AI brings real context to the table.",
        ),
    },
    "kitchen": {
        "title": "Deeter Kitchen",
        "kicker": "Meals that actually make it to the table",
        "lead": "Turn messy recipe photos and links into a clean personal cookbook, plan dinners in seconds, and shop from one aisle-sorted list.",
        "features": (
            ("Snap & save in seconds", "Import recipes from photos, PDFs, or links — neatly parsed into clean ingredients, servings, and steps.", None),
            ("One-tap grocery lists", "Pick your dinners for the week and merge every ingredient into one checkable, aisle-sorted list.", None),
            ("Cook & share together", "Send a clean public link to any recipe, let friends fork their own version, and swap real cooking notes.", None),
        ),
        "cta": ("Sign up for Kitchen", "/kitchen/signup"),
        "note": "Open now — request access here or from any shared recipe link.",
    },
    "trainer": {
        "title": "Deeter Trainer",
        "kicker": "Understand the work hiding inside every mile",
        "lead": "Read runs second by second, auto-detect strides and intervals, track threshold and speed load, and keep training grounded in your own history.",
        "features": (
            ("Every fast segment, surfaced", "Spot strides, track reps, races, and threshold efforts automatically — not just blurry weekly averages.", None),
            ("Load that respects your body", "Follow speed points, aerobic fitness, shoe mileage, and recovery trends side by side.", None),
            ("Built for athletes & coaches", "Run self-coached rolling blocks or invite a coach to review plans and prescribe workouts cleanly.", None),
        ),
        "cta": ("Log in to Trainer", "/login?next=/apps/trainer"),
        "note": "New Trainer accounts are currently invitation-only.",
    },
    "studio": {
        "title": "Deeter Studio",
        "kicker": "Private pilot in development",
        "lead": "Turn a messy list of ideas into shipped software — with parallel AI lanes, live timelines, and crisp one-tap phone decisions.",
        "features": (
            ("Capture every idea", "Log requests from any conversation so great ideas never get buried in chat history.", None),
            ("Parallel agent lanes", "Work flows in priority and dependency order with automated tests, safety gates, and file-claim protection.", None),
            ("Decisions without babysitting", "Follow live progress on one timeline and get a plain-English card only when your call is needed.", None),
        ),
        "note": "Standalone Studio is a private pilot in development and is not open for public access.",
    },
    "privacy": {
        "title": "Privacy",
        "kicker": "Deeter",
        "lead": "What the public Deeter site does, and where to find privacy details for the services you can use.",
    },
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
        request=request,
        page=page,
        content=PAGES[page],
        prefix=PREFIX if preview else "",
        noindex=NOINDEX if preview else None,
        preview=preview,
        pillars=HOME_PILLARS,
        trainer_demo=TRAINER_DEMO,
        kitchen_demo=KITCHEN_DEMO,
        studio_demo=STUDIO_DEMO,
    )
    headers = {"X-Robots-Tag": NOINDEX} if preview else None
    return HTMLResponse(body, headers=headers)


@router.get("/")
def home(request: Request):
    return _response(request, "home")


@router.get("/{page}")
def product(request: Request, page: str):
    if page not in {"kitchen", "trainer", "studio", "privacy"}:
        raise HTTPException(status_code=404)
    return _response(request, page)


@published_router.get("/")
def published_home(request: Request):
    return _response(request, "home", preview=False)


@published_router.get("/{page}")
def published_product(request: Request, page: str):
    if page not in {"kitchen", "trainer", "studio", "privacy"}:
        raise HTTPException(status_code=404)
    return _response(request, page, preview=False)
