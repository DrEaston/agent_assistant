"""Deeter's public product site and its isolated preview."""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from core import ui
from core.ui import page_layouts

PREFIX = "/product-preview"
PUBLISHED_PREFIX = "/_public-site"
CANONICAL_ORIGIN = "https://deeter.ai"
PUBLIC_HOSTS = frozenset({"deeter.ai", "www.deeter.ai"})
PUBLIC_PATHS = {
    "/": "home", "/kitchen": "kitchen", "/trainer": "trainer",
    "/studio": "studio", "/privacy": "privacy",
}
NOINDEX = "noindex, nofollow, noarchive"
router = APIRouter(prefix=PREFIX)
site_router = APIRouter(include_in_schema=False)
published_router = APIRouter(prefix=PUBLISHED_PREFIX, include_in_schema=False)
templates = ui.templates(Path(__file__).parent / "templates")
HOME_LAYOUT_KEY = "deeter_home"
SANDBOX_LAYOUT_KEY = "visual_sandbox"
_state = {"is_admin": lambda request: False}


def configure(is_admin):
    """api.py hands in its admin check; edit mode appears only when it says yes."""
    _state["is_admin"] = is_admin


def _is_admin(request):
    try:
        return bool(_state["is_admin"](request))
    except Exception:  # no sign-in information on this request: not an admin
        return False


def _pace_per_mile(seconds, miles):
    pace_seconds = round(seconds / miles)
    return f"{pace_seconds // 60}:{pace_seconds % 60:02d}/mi"


_STRIDE_INPUTS = (
    (11, 0.05),
    (12, 0.05),
    (11, 0.05),
    (11, 0.05),
    (12, 0.05),
    (11, 0.05),
    (10, 0.05),
)

TRAINER_DEMO = {
    "title": "Afternoon Run",
    "subtitle": "Easy run + 7 fast strides · 1 Hz GPS",
    "distance": "4.36",
    "time": "39:18",
    "pace": "9:01",
    "strides_avg_pace": "3:44/mi",
    "speed_points": 193,
    "threshold_pace": "5:50",
    "weekly_speed_load": 195,
    "weekly_speed_limit": 763,
    "weekly_speed_pct": 26,
    "route_image": "/static/ui/public-site/trainer-route-real.png",
    "strides": tuple(
        {"number": number, "seconds": seconds, "duration": f"0:{seconds:02d}",
         "miles": miles, "distance": f"{miles:.2f} mi", "pace": _pace_per_mile(seconds, miles)}
        for number, (seconds, miles) in enumerate(_STRIDE_INPUTS, 1)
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
        "headline": "It's all in the deets.",
        "description": "Deeter connects your recipes, running telemetry, and software builds to your AI in one private shared memory — Kitchen, Trainer, and Studio.",
        "kicker": "Deeter",
        "lead": "One place for what you cook, how you train, and what you build — wired straight into your AI so it picks up right where you left off.",
        "features": (
            ("Trainer", "Understand every stride, split, and threshold gain inside your miles — and adapt your training to how your body actually responds.", "trainer"),
            ("Kitchen", "Snap recipe cards, plan the week, share favorite links with friends, and check off one aisle-sorted shopping list.", "kitchen"),
            ("Studio", "Drop in ideas from your phone, let AI agents plan, code, test, and ship in parallel, and tap in only when a real decision needs you.", "studio"),
        ),
        "cta": ("Try Kitchen free", "/kitchen/signup"),
        "secondary_cta": ("Explore the demos", "#demos"),
        "note": "Kitchen & Trainer are open now · Studio is a private pilot",
        "memory": (
            "A shared memory you actually control",
            "Stop re-explaining your week to every new chat window. Deeter keeps your preferences, recipes, workouts, and decisions in one structured home — so any connected AI brings real context to the table.",
        ),
    },
    "kitchen": {
        "title": "Deeter Kitchen",
        "description": "Snap recipe photos or PDFs into a clean personal cookbook, plan weekly dinners, ask Deeter to adapt recipes, and shop from one aisle-sorted list.",
        "kicker": "Your recipes, finally organized",
        "lead": "Snap a photo of any recipe card or PDF into a clean personal cookbook, pick dinners for the week, and shop from one aisle-sorted list — ready to use the moment you verify your email.",
        "features": (
            ("Snap & save in seconds", "Import recipes from photos or PDFs — neatly parsed into clean ingredients, 2/4 servings, and bold-timed steps.", None),
            ("One-tap grocery lists", "Pick your dinners for the week and merge every ingredient into one checkable, aisle-sorted list.", None),
            ("Ask Deeter while you cook", "Scale a recipe, swap an ingredient, or add milk to your list by text or voice — with a Save/Discard review card before anything changes.", None),
            ("Cook & share together", "Send a clean public link to any recipe, let friends fork their own version, and swap real cooking notes.", None),
        ),
        "cta": ("Sign up for Kitchen", "/kitchen/signup"),
        "secondary_cta": ("Try the live demo", "#kitchen-demo"),
        "note": "Free to start · Verify your email and cook right away · No approval wait.",
    },
    "trainer": {
        "title": "Deeter Trainer",
        "description": "Analyze COROS runs second by second, auto-detect strides and intervals, track threshold pace and speed load, and get Ask Deeter AI coaching grounded in your own watch history.",
        "kicker": "Understand the work hiding inside every mile",
        "lead": "Read runs second by second straight from your COROS watch — auto-detect strides and intervals, track threshold pace and weekly speed load, and ask Deeter about your training.",
        "features": (
            ("Every fast segment, surfaced", "Spot strides, track reps, races, and threshold efforts automatically — not just blurry weekly averages.", None),
            ("Direct COROS watch sync", "Connect your COROS account directly for second-by-second FIT files, pace-colored GPS maps, and automatic history sync.", None),
            ("Ask Deeter AI coaching", "Ask about a race, check remaining weekly speed points, score a workout, or log run reflections by text or voice.", None),
            ("Load that respects your body", "Follow speed points, aerobic fitness, shoe mileage, and recovery trends side by side.", None),
        ),
        "cta": ("Sign up for Trainer", "/trainer/signup"),
        "secondary_cta": ("Try the live demo", "#trainer-demo"),
        "note": "Open now for COROS watches · Verify your email and connect COROS in two minutes.",
    },
    "studio": {
        "title": "Deeter Studio",
        "description": "Turn ideas from your phone into shipped software with parallel AI lanes, live timelines, automated tests, and crisp one-tap decision cards.",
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
        "description": "How the public Deeter website handles requests and where to find privacy details for signed-in Kitchen and Trainer accounts.",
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


def _hostname(host):
    return str(host or "").split(":", 1)[0].rstrip(".").lower()


def is_public_host(host):
    return _hostname(host) in PUBLIC_HOSTS


def canonical_url_for(page):
    suffix = "/" if page == "home" else f"/{page}"
    return CANONICAL_ORIGIN + suffix


def robots_txt(host):
    """Serve allow/disallow rules for deeter.ai and block indexing on legacy/preview hosts."""
    if is_public_host(host):
        lines = [
            "User-agent: *",
            "Allow: /",
            "Allow: /kitchen",
            "Allow: /trainer",
            "Allow: /studio",
            "Allow: /privacy",
            "Allow: /static/ui/",
            "Disallow: /login",
            "Disallow: /register",
            "Disallow: /forgot-password",
            "Disallow: /reset-password/",
            "Disallow: /kitchen/signup",
            "Disallow: /trainer/signup",
            "Disallow: /join/",
            "Disallow: /apps/",
            "Disallow: /chat/",
            "Disallow: /ask/",
            "Disallow: /api/",
            "Disallow: /mcp",
            "Disallow: /oauth/",
            "Disallow: /cron/",
            "Disallow: /recipes/shared/",
            "Disallow: /product-preview",
            "Disallow: /_public-site",
            "",
            f"Sitemap: {CANONICAL_ORIGIN}/sitemap.xml",
            "",
        ]
    else:
        lines = ["User-agent: *", "Disallow: /", ""]
    return PlainTextResponse("\n".join(lines))


def sitemap_xml():
    """XML sitemap listing only the five public canonical Deeter pages."""
    urls = "".join(f"  <url><loc>{CANONICAL_ORIGIN}{path}</loc></url>\n" for path in PUBLIC_PATHS)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}"
        "</urlset>\n"
    )
    return Response(xml, media_type="application/xml")


def published_target(host, path, method="GET", authenticated=False):
    """Return the internal product path only for signed-out reads on Deeter's new host."""
    hostname = _hostname(host)
    page = PUBLIC_PATHS.get(path.rstrip("/") or "/")
    if hostname not in PUBLIC_HOSTS or page is None or method not in {"GET", "HEAD"} or authenticated:
        return None
    suffix = "/" if page == "home" else f"/{page}"
    return PUBLISHED_PREFIX + suffix


def _response(request, page, preview=True, edit=False):
    """edit: an admin's own copy of the page with Visual Edit Mode; only ever True after an admin check."""
    edit = bool(edit and page == "home" and _is_admin(request))
    body = templates.get_template("public_site.html").render(
        request=request,
        page=page,
        content=PAGES[page],
        prefix=PREFIX if preview else "",
        canonical_url=None if preview or edit else canonical_url_for(page),
        noindex=NOINDEX if preview or edit else None,
        visual_page_key=HOME_LAYOUT_KEY,
        visual_layout=page_layouts.get(HOME_LAYOUT_KEY) if page == "home" else None,
        visual_edit=edit,
        preview=preview,
        pillars=HOME_PILLARS,
        trainer_demo=TRAINER_DEMO,
        kitchen_demo=KITCHEN_DEMO,
        studio_demo=STUDIO_DEMO,
    )
    headers = {"X-Robots-Tag": NOINDEX} if preview or edit else None
    if edit:
        headers["Cache-Control"] = "no-store"
    return HTMLResponse(body, headers=headers)


@site_router.get("/site")
def edit_site(request: Request):
    """The homepage visitors see at deeter.ai, with Visual Edit Mode, for a signed-in admin only."""
    if not _is_admin(request):
        raise HTTPException(status_code=404)
    return _response(request, "home", preview=False, edit=True)


@router.get("/")
def home(request: Request):
    return _response(request, "home", edit=True)


@site_router.get("/site/editor")
def admin_editor_sandbox(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=404)
    return editor_sandbox(request)


@router.get("/editor")
def editor_sandbox(request: Request):
    """A small page that shows the editor on plain blocks. Anyone can look; only an admin gets the editing tools."""
    edit = _is_admin(request)
    body = templates.get_template("visual_sandbox.html").render(
        request=request, prefix=PREFIX, noindex=NOINDEX, visual_page_key=SANDBOX_LAYOUT_KEY,
        visual_layout=page_layouts.get(SANDBOX_LAYOUT_KEY), visual_edit=edit)
    return HTMLResponse(body, headers={"X-Robots-Tag": NOINDEX, "Cache-Control": "no-store"} if edit else {"X-Robots-Tag": NOINDEX})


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
