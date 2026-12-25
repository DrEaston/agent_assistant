"""Kitchen's new-style pages: This week (the meal plan), Recipes (the library) and a recipe.

api.py still owns recipe and meal-plan data, so it loads them and calls these render functions. The older pages
(import, manage, build a meal, recipe details) stay in templates/recipe_*.html until they move too.
"""

import re
from pathlib import Path

from fastapi.responses import HTMLResponse
from markupsafe import Markup, escape

from apps.kitchen.manifest import APP as KITCHEN_APP
from apps.kitchen import onboarding
from apps.kitchen.recipe_content import parse_instructions
from core import ai_usage, ui

_templates = ui.templates(Path(__file__).parent / "templates")
REPORT_URL = "/apps/recipes/grocery-lists/feedback"

TABS = (
    ("This week", "/apps/recipes"),
    ("Recipes", "/apps/recipes/library"),
    ("Shopping", "/apps/recipes/grocery-lists"),
    ("Friends", "/apps/recipes/friends"),
    ("Add", "/apps/recipes/import"),
    ("Help", "/apps/recipes/help"),
)

# Filter chips on the recipe library: (label, words that count). A chip shows when 2+ recipes match it.
CHIPS = (
    ("Chicken", ("chicken",)),
    ("Pork", ("pork",)),
    ("Beef", ("beef", "steak", "burger")),
    ("Turkey", ("turkey",)),
    ("Sausage", ("sausage",)),
    ("Fish", ("salmon", "fish", "shrimp", "tilapia", "cod")),
    ("Soups", ("soup", "stew", "chili")),
    ("Pasta", ("pasta", "spaghetti", "penne", "rigatoni", "linguine", "gnocchi", "noodle")),
    ("Bowls", ("bowl",)),
    ("Baking", ("sourdough", "bread", "roll", "cookie", "cake", "pie", "muffin", "biscuit")),
    ("Veggie", ("veggie", "vegetarian", "bean", "chickpea", "lentil", "tofu")),
)


def render(name, **context):
    context.setdefault("app", KITCHEN_APP)
    context.setdefault("report_url", REPORT_URL)
    context.setdefault("tabs", TABS)
    context.setdefault("ai_allowance", allowance_view(ai_usage.status()))
    return HTMLResponse(_templates.get_template(name).render(**context))


def allowance_view(status):
    """Small, content-free Kitchen presentation for an approved beta member."""
    if not status:
        return None
    daily, monthly = status["daily"], status["monthly"]
    binding = status.get("binding")
    if binding == "disabled":
        message = "AI is not enabled for this Kitchen account. Manual Kitchen tools still work."
    elif binding == "daily":
        message = f"Daily AI credits are used. They reset {daily['reset_at']}. Manual tools still work."
    elif binding == "monthly":
        message = f"Monthly AI credits are used. They reset {monthly['reset_at']}. Manual tools still work."
    elif binding == "shared":
        message = f"The shared beta AI allowance is used. It resets {status['shared']['reset_at']}. Manual tools still work."
    else:
        message = (f"AI credits: {daily['remaining']} of {daily['limit'] + daily['granted']} left today; "
                   f"{monthly['remaining']} of {monthly['limit'] + monthly['granted']} left this month. "
                   f"Daily credits reset {daily['reset_at']}.")
    deep = status.get("deep") or {}
    return {"message": message, "available": status["enabled"] and binding is None,
            "near_limit": binding is not None or daily["remaining"] <= 1 or monthly["remaining"] <= 5,
            "deep_daily_remaining": deep.get("daily_remaining", 0),
            "deep_daily_limit": deep.get("daily_limit", 0),
            "deep_monthly_remaining": deep.get("monthly_remaining", 0),
            "deep_monthly_limit": deep.get("monthly_limit", 0)}


def privacy_page(contact):
    return render("kitchen_privacy.html", title="Kitchen privacy", page_url="/kitchen/privacy",
                  updated="December 20, 2026", contact=contact)


def terms_page(contact):
    return render("kitchen_terms.html", title="Kitchen beta terms", page_url="/kitchen/terms",
                  updated="December 20, 2026", contact=contact,
                  default_daily=ai_usage.DEFAULT_DAILY_LIMIT, default_monthly=ai_usage.DEFAULT_MONTHLY_LIMIT)


def welcome_page(consent=None, error="", next_url=""):
    return render("kitchen_welcome.html", title="Welcome to Kitchen", page_url="/apps/recipes/welcome",
                  current="/apps/recipes", consent=consent, consent_error=error, next_url=next_url,
                  privacy_version=onboarding.PRIVACY_VERSION, terms_version=onboarding.TERMS_VERSION,
                  default_daily=ai_usage.DEFAULT_DAILY_LIMIT, default_monthly=ai_usage.DEFAULT_MONTHLY_LIMIT)


def help_page(contact):
    return render("kitchen_help.html", title="Kitchen help", page_url="/apps/recipes/help",
                  current="/apps/recipes/help", contact=contact)


def data_page(removal=None, error=""):
    return render("kitchen_data.html", title="Your Kitchen data", page_url="/apps/recipes/data",
                  current="/apps/recipes/help", removal=removal, removal_error=error)


def chips_for(meals):
    chips = []
    for label, words in CHIPS:
        count = sum(1 for m in meals if any(w in m["search"] for w in words))
        if count >= 2:
            chips.append({"label": label, "words": " ".join(words)})
    return chips


def library_rows(meals):
    """Recipes for lists: id, title, url, and lowercase text to search and filter on."""
    rows = []
    for meal in meals:
        title = meal.get("display_title") or meal.get("title") or "Recipe"
        rows.append({
            "id": meal["id"], "title": title, "url": f"/apps/recipes/meals/{meal['id']}",
            "search": (title + " " + (meal.get("display_ingredients_text") or "")).lower(),
            "is_favorite": bool(meal.get("is_favorite")),
            "image_url": recipe_image_url(meal),
            "maintenance": meal.get("maintenance"),
            "source_label": meal.get("source_label") or "Unknown",
        })
    return rows


# ---------------------------------------------------------------- one recipe

TWO_FOUR = re.compile(r"^(?P<name>.*?)\s*\((?P<two>[^|()]+)\|(?P<four>[^|()]+)\)\s*$")
STEP_NUMBER = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):-]\s*", re.I)
STAT = re.compile(r"\b(prep|cook(?:ing)?)\s*(?:time)?\s*[:-]\s*(\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?))\b", re.I)
SERVES = re.compile(r"\b(?:serves|servings?|yield|makes)\s*:?\s*(\d+(?:\s*-\s*\d+)?)\b", re.I)
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
TIME = re.compile(r"\b(\d+(?:\s*(?:-|–|to)\s*\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?|sec(?:ond)?s?))\b", re.I)


def recipe_image_url(meal):
    """Prefer the lazy cropped photo, falling back to an image upload but never a PDF preview."""
    bake_header_url = (meal.get("bake_header_image_url") or "").strip()
    if bake_header_url:
        return bake_header_url
    thumbnail_url = (meal.get("thumbnail_url") or "").strip()
    if thumbnail_url:
        return thumbnail_url
    filename = (meal.get("thumbnail_filename") or "").strip()
    return f"/uploads/{filename}" if filename.lower().endswith(IMAGE_EXTENSIONS) else ""


def recipe_stats(meal, has_scaled_servings=False):
    """Return only quick facts explicitly present in recipe text."""
    text = "\n".join((meal.get("display_ingredients_text") or "", meal.get("display_instructions_text") or ""))
    found = {}
    for match in STAT.finditer(text):
        key = "cook" if match.group(1).lower().startswith("cook") else "prep"
        found.setdefault(key, match.group(2).strip())
    serves = SERVES.search(text)
    stats = []
    if found.get("prep"):
        stats.append({"label": "Prep", "value": found["prep"]})
    if found.get("cook"):
        stats.append({"label": "Cook", "value": found["cook"]})
    if serves:
        stats.append({"label": "Servings", "value": serves.group(1)})
    elif has_scaled_servings:
        stats.append({"label": "Servings", "value": "2 or 4"})
    return stats


def ingredient_rows(lines):
    """Ingredient lines, with 2- and 4-serving amounts split out where the recipe has them ("Rice (3/4 cup | 1 1/2 cups)").

    Returns (rows, pantry, has_servings). Lines with no amount at all in a two-amount recipe are pantry staples.
    """
    rows, pantry = [], []
    cleaned = [re.sub(r"^[-*•]\s*", "", line.strip()) for line in lines if line.strip()]
    has_servings = any(TWO_FOUR.match(line) for line in cleaned)
    for line in cleaned:
        found = TWO_FOUR.match(line)
        if found:
            rows.append({"name": found["name"].strip(), "two": found["two"].strip(), "four": found["four"].strip()})
        elif has_servings and not re.search(r"\d", line):
            pantry.append(line)
        else:
            rows.append({"name": line, "two": "", "four": ""})
    return rows, pantry, has_servings


def step_html(text):
    """One step, escaped, with times in bold so they stand out while cooking."""
    return Markup(TIME.sub(lambda m: f"<strong>{m.group(1)}</strong>", str(escape(text))))


def steps(instructions_text):
    out = []
    for line in parse_instructions(instructions_text).steps:
        line = STEP_NUMBER.sub("", line.strip())
        if line:
            out.append({"html": step_html(line), "text": line})
    return out


def recipe_page(*, meal, sections, plan_item=None, cooked=False, history=(), pending_cards=(),
                restored=False, lineage=None, cooking_note="", note_history=(), bake_posts=(),
                bake_header=None, bake_error="", bake_done="", related_recipes=(), forks=(),
                community=None, community_error="", community_done="", maintenance=None,
                maintenance_error="", maintenance_done="", friend_shared=False):
    """sections: [(heading or None, [ingredient lines])]."""
    groups, pantry, has_servings = [], [], False
    for heading, lines in sections:
        rows, staples, servings = ingredient_rows(lines)
        has_servings = has_servings or servings
        pantry += staples
        if rows:
            groups.append({"heading": heading, "rows": rows})
    instructions = parse_instructions(meal.get("display_instructions_text"))
    step_list = steps(meal.get("display_instructions_text"))
    return render(
        "kitchen_recipe.html",
        meal=meal,
        title=meal.get("display_title") or meal.get("title") or "Recipe",
        groups=groups,
        pantry=pantry,
        has_servings=has_servings,
        image_url=bake_header["image_url"] if bake_header else recipe_image_url(meal),
        image_alt=(bake_header.get("caption") or f"A finished {meal.get('display_title') or meal.get('title') or 'recipe'}")
        if bake_header else "",
        quick_stats=recipe_stats(meal, has_servings),
        steps=step_list,
        recipe_tips=instructions,
        plan_item=plan_item,
        cooked=cooked,
        history=list(history),
        pending_cards=list(pending_cards),
        restored=restored,
        lineage=lineage,
        cooking_note=cooking_note,
        note_history=list(note_history),
        bake_posts=list(bake_posts),
        bake_header=bake_header,
        bake_error=bake_error,
        bake_done=bake_done,
        related_recipes=list(related_recipes), forks=list(forks),
        community=community or {"tips": [], "proposals": [], "is_owner": False},
        community_error=community_error, community_done=community_done,
        maintenance=maintenance,
        maintenance_error=maintenance_error,
        maintenance_done=maintenance_done,
        friend_shared=friend_shared,
        page_url=f"/apps/recipes/meals/{meal['id']}",
        current="/apps/recipes/library",
    )


def public_recipe_manage_page(*, meal, preview, active_snapshot=None, public_url="", attribution="",
                              share_state=None, friend_shared=False):
    return render(
        "public_recipe_manage.html",
        title=f"Share {preview.title}", meal=meal, preview=preview,
        recipe_tips=parse_instructions(preview.instructions),
        active_snapshot=active_snapshot, public_url=public_url, attribution=attribution,
        share_state=share_state,
        friend_shared=friend_shared,
        page_url=f"/apps/recipes/meals/{meal['id']}/public-share",
        current="/apps/recipes/library",
    )


def public_recipe_page(recipe, token, bake_posts=(), related_recipes=(), forks=(), community=None):
    """Render the anonymous, read-only output without Dieter's signed-in shell."""
    response = render(
        "public_recipe.html", title=recipe.title, recipe=recipe,
        recipe_tips=parse_instructions(recipe.instructions), bake_posts=list(bake_posts),
        bake_header=next((post for post in bake_posts if post.get("is_header")), None),
        related_recipes=list(related_recipes), forks=list(forks), token=token,
        community=community or {"tips": [], "proposals": []},
        page_url=f"/recipes/shared/{token}", report_url=None,
    )
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


def recipe_fork_page(recipe, token):
    return render(
        "recipe_fork.html", title=f"Fork {recipe.title}", recipe=recipe, token=token,
        page_url=f"/apps/recipes/fork/{token}", current="/apps/recipes/library",
    )


def week_page(*, planned, shopping, recent, recipe_count=None, thanksgiving=None, added=False,
              favorites=(), friend_shared=()):
    planned_ids = {item.get("source_id") for item in planned if item.get("source_id")}
    return render("kitchen_week.html", planned=planned, shopping=shopping, recent=recent, planned_ids=planned_ids,
                  recipe_count=len(recent) if recipe_count is None else recipe_count,
                  thanksgiving=thanksgiving, added=added,
                  favorites=list(favorites), friend_shared=list(friend_shared),
                  page_url="/apps/recipes", current="/apps/recipes")


def friends_page(relationships, message="", friend_shared=()):
    return render("kitchen_friends.html", title="Kitchen friends", relationships=relationships,
                  message=message, friend_shared=list(friend_shared),
                  page_url="/apps/recipes/friends", current="/apps/recipes/friends")


def library_page(*, meals, planned_ids=()):
    rows = library_rows(meals)
    return render("kitchen_recipes.html", meals=rows, chips=chips_for(rows), planned_ids=set(planned_ids),
                  page_url="/apps/recipes/library", current="/apps/recipes/library")
