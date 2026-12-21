"""Thanksgiving 2026, kept read-only (Curtis, Dec 6: "Thanksgiving is done ... archive it").

The planner (apps/kitchen/thanksgiving/) ran as its own Cloud Run service with its own database. Once it's archived
the main app no longer forwards /thanksgiving there; instead it shows a saved copy of the plan: the menu, every
dish's recipe at the size that was cooked, and the timeline. The copy is taken from the service the first time
/thanksgiving (or the kitchen_thanksgiving_archive tool) is used while the service is still running, and kept in
this app's database, so the service can then be turned off.

Nothing here changes: no checking off, timers, voice or edits. The shareable menu (/thanksgiving/menu and
/thanksgiving/menu/<dish>) keeps working for anyone with the link, without who-cooked-what.
"""

import json
import re
from hashlib import sha256
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from apps.kitchen.manifest import APP as KITCHEN_APP
from apps.kitchen.thanksgiving import menu, planner
from core import ui
from database import get_current_user_id

router = APIRouter()
_templates = ui.templates(Path(__file__).parent / "templates")
_state = {"db": None, "fetch": None, "ready": False}

SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_tg_archive (
    user_id INTEGER PRIMARY KEY,
    saved_at TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    dishes_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kitchen_tg_recipe_links (
    user_id INTEGER NOT NULL REFERENCES users(id),
    dish_id INTEGER NOT NULL,
    recipe_id INTEGER NOT NULL REFERENCES recipe_complete_meals(id),
    linked_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, dish_id),
    UNIQUE (user_id, recipe_id)
);
"""


def configure(db, fetch=None):
    """fetch: () -> (plan, dishes) from the Thanksgiving service for the signed-in user, or None when it's gone."""
    _state.update(db=db, fetch=fetch, ready=False)


def _conn():
    conn = _state["db"].connect()
    if not _state["ready"]:  # made on first use: live, the database is restored after this module loads
        conn.executescript(SCHEMA)
        _state["ready"] = True
    return conn


def saved(user_id=None):
    """(plan, dishes, saved_at) for this person, or for the only saved archive when nobody is signed in (the
    shareable menu). None when nothing is saved."""
    conn = _conn()
    if user_id:
        row = conn.execute("SELECT * FROM kitchen_tg_archive WHERE user_id = ?", (int(user_id),)).fetchone()
    else:
        row = conn.execute("SELECT * FROM kitchen_tg_archive ORDER BY saved_at DESC LIMIT 1").fetchone()
    if not row:
        return None
    return json.loads(row["plan_json"]), json.loads(row["dishes_json"]), row["saved_at"]


def save(user_id, plan, dishes):
    _conn().execute(
        "INSERT INTO kitchen_tg_archive (user_id, saved_at, plan_json, dishes_json) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET saved_at = excluded.saved_at, plan_json = excluded.plan_json, "
        "dishes_json = excluded.dishes_json",
        (int(user_id), datetime.utcnow().isoformat(timespec="seconds"), json.dumps(plan, default=str),
         json.dumps(dishes, default=str)))
    _state["db"]._commit()


def ensure(user_id):
    """The saved copy, taking it from the service first if there isn't one yet (and the service still answers)."""
    found = saved(user_id)
    if found or not user_id or not _state["fetch"]:
        return found
    try:
        plan, dishes = _state["fetch"]()
    except Exception as exc:
        print(f"Warning: Thanksgiving archive couldn't reach the service: {type(exc).__name__}")
        return None
    if not plan:
        return None
    save(user_id, dict(plan), [_plain(d) for d in dishes])
    return saved(user_id)


def _plain(dish):
    """What the archive keeps of a dish: name, course, cook, recipe at its cooked size, notes and steps."""
    dish = dict(dish)
    steps = dish.get("steps")
    if steps is None:
        try:
            steps = json.loads(dish.get("steps_json") or "[]")
        except ValueError:
            steps = []
    keep = ("id", "name", "category", "cook", "ingredients_text", "instructions_text", "notes", "size_label")
    return {**{k: dish.get(k) for k in keep}, "steps": steps}


# ---------------------------------------------------------------- what the pages show

def view(plan, dishes, private=True):
    """The page's data. private=False (the shareable menu) leaves out who cooked what and the timeline."""
    dinner = planner.parse_dt(plan["dinner_at"])
    served = [d for d in dishes if d.get("category") != "prep"]
    courses = [{"label": c["label"], "dishes": [{"id": e["dish"]["id"], "name": e["dish"]["name"],
                                                "cook": e["dish"].get("cook") if private else "",
                                                "blurb": e.get("blurb") or ""} for e in c["dishes"]]}
               for c in menu.courses(dishes) if c["dishes"]]
    out = {"title": plan.get("title") or "Thanksgiving", "dinner": dinner,
           "dinner_label": f"{planner.short_date(dinner)} {dinner.year}, dinner at {planner.format_clock(dinner)}",
           "courses": courses, "dish_count": len(served), "private": private, "days": []}
    if private:
        tasks = planner.build_timeline(plan, dishes)
        out["days"] = [{"label": g["label"], "subtitle": g["subtitle"],
                        "tasks": [{"time": planner.format_clock(t["start"]), "title": t["title"],
                                   "dish": t["dish_name"], "dish_id": t["dish_id"], "cook": t["cook"],
                                   "length": planner.format_duration(t["minutes"]) if t["minutes"] else ""}
                                  for t in g["tasks"]]}
                       for g in planner.group_by_day(tasks, dinner)]
        out["cooks"] = plan.get("cooks") or ""
    return out


def dish_view(dish, private=True):
    return {"id": dish["id"], "name": dish["name"], "cook": dish.get("cook") if private else "",
            "size": dish.get("size_label") or "", "notes": (dish.get("notes") or "") if private else "",
            "ingredients": planner.recipe_sections(dish.get("ingredients_text")),
            "instructions": planner.recipe_sections(dish.get("instructions_text"))}


def _render(name, **context):
    context.setdefault("app", KITCHEN_APP)
    return HTMLResponse(_templates.get_template(name).render(**context))


def _archive_or_404(private):
    found = ensure(get_current_user_id()) if private else saved()
    if not found:
        raise HTTPException(status_code=404, detail="Thanksgiving hasn't been saved here.")
    return found


@router.get("/thanksgiving", response_class=HTMLResponse)
def archive_page(request: Request):
    plan, dishes, saved_at = _archive_or_404(private=True)
    return _render("tg_archive.html", archive=view(plan, dishes), saved_at=saved_at[:10])


@router.get("/thanksgiving/menu", response_class=HTMLResponse)
def menu_page(request: Request):
    private = bool(get_current_user_id())
    plan, dishes, saved_at = _archive_or_404(private)
    return _render("tg_archive.html", archive=view(plan, dishes, private=private), saved_at=saved_at[:10])


@router.get("/thanksgiving/menu/{dish_id}", response_class=HTMLResponse)
def dish_page(request: Request, dish_id: int):
    private = bool(get_current_user_id())
    plan, dishes, _ = _archive_or_404(private)
    dish = next((d for d in dishes if d["id"] == dish_id and d.get("category") != "prep"), None)
    if not dish:
        raise HTTPException(status_code=404, detail="That dish isn't on the menu.")
    return _render("tg_archive_dish.html", dish=dish_view(dish, private), title=plan.get("title") or "Thanksgiving",
                   private=private)


def recipe_title(dish):
    """The dish's name, with its batch size when it wasn't the recipe as written ("Pumpkin pie (Double)")."""
    size = (dish.get("size_label") or "").strip()
    plain = not size or size.startswith(("As written", "Full"))
    return dish["name"] if plain else f"{dish['name']} ({size.split(' · ')[0]})"


def _normalized(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _fingerprint(title, ingredients, instructions):
    """A stable content key. It contains no archive text and is never returned to callers."""
    parts = [_normalized(title), _normalized(ingredients), _normalized(instructions)]
    if not parts[0] or not parts[1]:
        return None
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def reconcile_recipes(user_id, reviewed_matches=None):
    """Dry-run exact personal matches, or record only an explicitly reviewed mapping."""
    if not user_id:
        raise ValueError("Sign in to reconcile the Thanksgiving archive.")
    found = saved(user_id)
    if not found:
        raise ValueError("Thanksgiving hasn't been saved here.")
    _, dishes, _ = found
    conn = _conn()
    rows = conn.execute(
        """SELECT id, user_id, COALESCE(NULLIF(edited_title, ''), title) AS display_title,
                         COALESCE(NULLIF(edited_ingredients_text, ''), ingredients_text) AS display_ingredients,
                         COALESCE(NULLIF(edited_instructions_text, ''), instructions_text) AS display_instructions
              FROM recipe_complete_meals"""
    ).fetchall()
    by_fingerprint = {}
    for row in rows:
        key = _fingerprint(row["display_title"], row["display_ingredients"], row["display_instructions"])
        if key:
            by_fingerprint.setdefault(key, []).append(row)
    existing = {row["dish_id"]: row["recipe_id"] for row in conn.execute(
        "SELECT dish_id, recipe_id FROM kitchen_tg_recipe_links WHERE user_id = ?", (int(user_id),)
    ).fetchall()}
    requested = {int(k): int(v) for k, v in (reviewed_matches or {}).items()}
    results = []
    dish_ids = {int(d["id"]) for d in dishes}
    if set(requested) - dish_ids:
        raise ValueError("A reviewed Thanksgiving dish no longer exists.")
    for dish in dishes:
        if dish.get("category") == "prep":
            continue
        dish_id = int(dish["id"])
        linked_id = existing.get(dish_id)
        if linked_id:
            owned = next((r for r in rows if r["id"] == linked_id and r["user_id"] == int(user_id)), None)
            results.append({"dish_id": dish_id, "dish": dish.get("name") or "", "status": "already_linked",
                            "recipe_id": linked_id if owned else None})
            continue
        key = _fingerprint(recipe_title(dish), dish.get("ingredients_text"), dish.get("instructions_text"))
        candidates = by_fingerprint.get(key, []) if key else []
        owned = [r for r in candidates if r["user_id"] == int(user_id)]
        if len(owned) == 1:
            status, recipe_id = "matched", owned[0]["id"]
        elif len(owned) > 1:
            status, recipe_id = "ambiguous", None
        elif candidates:
            status, recipe_id = "source_only", None
        else:
            status, recipe_id = "missing", None
        results.append({"dish_id": dish_id, "dish": dish.get("name") or "", "status": status,
                        "recipe_id": recipe_id})
    if requested:
        result_by_dish = {result["dish_id"]: result for result in results}
        for dish_id, recipe_id in requested.items():
            result = result_by_dish[dish_id]
            if result["status"] != "matched" or result["recipe_id"] != recipe_id:
                raise ValueError(f"Dish {dish_id} no longer has the reviewed personal recipe match.")
        for dish_id, recipe_id in requested.items():
            conn.execute(
                """INSERT INTO kitchen_tg_recipe_links (user_id, dish_id, recipe_id)
                   VALUES (?, ?, ?) ON CONFLICT(user_id, dish_id) DO NOTHING""",
                (int(user_id), dish_id, recipe_id),
            )
            result_by_dish[dish_id]["status"] = "linked"
        _state["db"]._commit()
    statuses = ("matched", "linked", "already_linked", "ambiguous", "missing", "source_only")
    return {"dry_run": not bool(requested), "results": results,
            "counts": {status: sum(r["status"] == status for r in results) for status in statuses}}


def save_to_recipes(user_id, dish_ref):
    """Copy one archived dish into Kitchen's recipe library, at the size it was cooked. dish_ref: id or part of the
    name. Saving the same dish twice gives back the recipe already saved. Returns {"recipe_id", "title", "url"}."""
    found = saved(user_id)
    if not found:
        raise ValueError("Thanksgiving hasn't been saved here.")
    _, dishes, _ = found
    ref = str(dish_ref or "").strip().lower()
    dish = next((d for d in dishes if str(d["id"]) == ref), None) or next(
        (d for d in dishes if ref and ref in (d.get("name") or "").lower() and d.get("category") != "prep"), None)
    if not dish or dish.get("category") == "prep":
        raise ValueError(f"No Thanksgiving dish matches {dish_ref!r}.")
    if not (dish.get("ingredients_text") or "").strip():
        raise ValueError(f"{dish['name']} has no recipe (someone else brought it).")
    title = recipe_title(dish)
    meal_id = _state["db"].create_saved_recipe_meal(title, dish["ingredients_text"], dish.get("instructions_text") or "")
    _conn().execute(
        """INSERT INTO kitchen_tg_recipe_links (user_id, dish_id, recipe_id) VALUES (?, ?, ?)
           ON CONFLICT(user_id, dish_id) DO UPDATE SET recipe_id = excluded.recipe_id, linked_at = CURRENT_TIMESTAMP""",
        (int(user_id), int(dish["id"]), meal_id),
    )
    _state["db"]._commit()
    return {"recipe_id": meal_id, "title": title, "url": f"/apps/recipes/meals/{meal_id}"}


@router.post("/thanksgiving/menu/{dish_id}/save")
def save_dish(dish_id: int):
    try:
        result = save_to_recipes(get_current_user_id(), dish_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RedirectResponse(url=result["url"], status_code=303)


@router.get("/thanksgiving/{rest:path}", include_in_schema=False)
def anything_else(rest: str):
    """The planner's other pages (timeline, shopping, cook mode ...) are archived: go to the archive."""
    return RedirectResponse(url="/thanksgiving", status_code=303)


def summary(user_id):
    """For the connector: the archived menu and where to see it, saving the copy first if needed."""
    found = ensure(user_id)
    if not found:
        return {"archived": False, "message": "Thanksgiving hasn't been saved here, and the planner can't be reached."}
    plan, dishes, saved_at = found
    data = view(plan, dishes)
    return {"archived": True, "saved_at": saved_at, "url": "/thanksgiving", "title": data["title"],
            "dinner": data["dinner_label"],
            "menu": [{"course": c["label"], "dishes": [d["name"] for d in c["dishes"]]} for c in data["courses"]]}
