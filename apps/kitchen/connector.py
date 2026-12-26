"""Kitchen tools for Claude (core/connector): shopping lists and the recipe library, as the signed-in user."""

from datetime import datetime

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet, site_url, text_list, whole_number

from . import recipe_changes
from .cookbooks import CookbookStore, MaintenanceConflict, MaintenanceError
from .planner.store import PlannerStore, rank_meals
from .shopping import router as shopping
from .taste import TasteStore


class KitchenToolSet(ToolSet):
    """Keep app-scoped pilot accounts out after Kitchen access is removed."""

    def _allowed(self, user):
        from core.invitations import Invitations

        user_id = (user or {}).get("id")
        if not user_id:
            return True
        memberships = Invitations(shopping._state["db"])
        return not memberships.is_pilot_user(user_id) or memberships.is_active("kitchen", user_id)

    def list(self, user=None):
        return super().list(user) if self._allowed(user) else []

    def call(self, name, arguments, user=None):
        if not self._allowed(user):
            raise ToolError("This account no longer has Kitchen access.")
        return super().call(name, arguments, user)


def _list(list_id):
    grocery_list = shopping.store().get_list(whole_number(list_id, "list_id"))
    if not grocery_list:
        raise ToolError(f"There's no shopping list {list_id}. Use kitchen_list_shopping_lists to find one.")
    return grocery_list


def _brief(grocery_list, items):
    return {"id": grocery_list["id"], "title": grocery_list.get("title") or "Shopping list",
            "status": grocery_list.get("status") or "active", "created": shopping.friendly_date(grocery_list.get("created_at")),
            "items_left": items["left"], "items_total": items["total"],
            "url": site_url(f"{shopping.BASE}/{grocery_list['id']}")}


def _view(grocery_list):
    items = shopping.list_items(grocery_list)
    view = _brief(grocery_list, items)
    view["for_meals"] = [m["title"] for m in items["meals"] + items["dishes"]]
    view["aisles"] = [{"aisle": section["name"], "items": [
        {"key": item["key"], "text": item["text"], "amount": item.get("amount") or "",
         "for": item.get("dishes") or [], "checked": item["key"] in items["checked"],
         "typed_in": bool(item.get("extra_id")), "from_app": item.get("linked") or []}
        for item in section["items"]]} for section in items["sections"]]
    return view


def _items_by_key(grocery_list):
    items = shopping.list_items(grocery_list)
    return {item["key"]: item for section in items["sections"] for item in section["items"]}


def _known_keys(grocery_list, keys):
    by_key = _items_by_key(grocery_list)
    missing = [k for k in keys if k not in by_key]
    if missing:
        raise ToolError(f"These keys aren't on list {grocery_list['id']}: {', '.join(missing)}. "
                        "Read the list with kitchen_get_shopping_list for the right keys.")
    return by_key


# ---------------------------------------------------------------- handlers

def list_lists(args):
    status = "done" if args.get("finished") else "active"
    lists = shopping.store().get_lists(status, 20)
    return {"lists": [_brief(g, shopping.list_items(g)) for g in lists]}


def get_list(args):
    return _view(_list(args.get("list_id")))


def week_list(args):
    """The newest active list, flattened for a grocery-ordering connector."""
    lists = shopping.store().get_lists("active", 1)
    if not lists:
        return {"shopping_list": None, "items": [], "message": "There is no active Kitchen shopping list."}
    grocery_list = lists[0]
    items = shopping.list_items(grocery_list)
    checked = items["checked"]
    plain = [
        {"name": item["text"], "amount": item.get("amount") or "", "aisle": section["name"]}
        for section in items["sections"]
        if section["name"] != shopping.shopping_list.PANTRY_CHECK
        for item in section["items"]
        if item["key"] not in checked
    ]
    return {"shopping_list": _brief(grocery_list, items), "items": plain}


def add_items(args):
    grocery_list = _list(args.get("list_id"))
    for line in text_list(args.get("items"), "items"):
        shopping.store().add_extra(grocery_list["id"], line)
    return _view(grocery_list)


def check_items(args):
    grocery_list = _list(args.get("list_id"))
    keys = text_list(args.get("keys"), "keys")
    _known_keys(grocery_list, keys)
    checked = args.get("checked", True) is not False
    for key in keys:
        shopping.store().set_checked(grocery_list["id"], key, checked)
    return _view(grocery_list)


def remove_items(args):
    grocery_list = _list(args.get("list_id"))
    keys = text_list(args.get("keys"), "keys")
    by_key = _known_keys(grocery_list, keys)
    links = {link["item_key"]: link for link in shopping.store().get_links(grocery_list["id"])}
    fixed = [by_key[k]["text"] for k in keys if not by_key[k].get("extra_id") and k not in links]
    if fixed:
        raise ToolError(f"{', '.join(fixed)} come from the list's recipes, so they can't be removed one by one. "
                        "Check them off instead, or ask the person to take the meal off the list.")
    for key in keys:
        if key in links:  # another app's item: it goes back to that app's own list (e.g. Thanksgiving's)
            shopping.store().remove_link(grocery_list["id"], links[key]["source_app"], links[key]["source_key"])
        else:
            shopping.store().delete_extra(grocery_list["id"], by_key[key]["extra_id"])
    return _view(grocery_list)


def create_list(args):
    title = " ".join(str(args.get("title") or "").split())[:120] or shopping.default_title()
    list_id = shopping.store().create_list(title, [])
    if args.get("items"):
        for line in text_list(args.get("items"), "items"):
            shopping.store().add_extra(list_id, line)
    return _view(shopping.store().get_list(list_id))


def finish_list(args):
    grocery_list = _list(args.get("list_id"))
    carry = text_list(args.get("carry_over"), "carry_over") if args.get("carry_over") else []
    by_key = _known_keys(grocery_list, carry)
    answer = {"finished": _brief(grocery_list, shopping.list_items(grocery_list))}
    if carry:
        title = (" ".join(str(args.get("new_title") or "").split())[:120]
                 or "Next trip · " + shopping.friendly_date(datetime.now().isoformat()))
        new_id = shopping.store().create_list(title, [])
        links = {link["item_key"]: link for link in shopping.store().get_links(grocery_list["id"])}
        for key in carry:
            item = by_key[key]
            if key in links:  # another app's item (e.g. Thanksgiving): carry it on, still linked to that app
                link = links[key]
                shopping.store().move_link(grocery_list["id"], link["source_app"], link["source_key"], new_id)
                continue
            shopping.store().add_extra(new_id, f"{item['text']} ({item['amount']})" if item.get("amount") else item["text"])
        answer["next_trip"] = _view(shopping.store().get_list(new_id))
    shopping.store().set_status(grocery_list["id"], "done")
    answer["finished"]["status"] = "done"
    return answer


def search_recipes(args):
    from .search import rank_recipes

    store = CookbookStore(shopping._state["db"])
    recipes = [dict(row) for row in shopping._state["db"].get_recipe_complete_meals() if row["status"] == "ready"]
    states = store.meal_ranking_states()
    for recipe in recipes:
        state = states.get(recipe["id"], {})
        recipe["maintenance"] = state.get("maintenance")
        recipe["is_owner"] = bool(state.get("is_owner"))
    matches = rank_recipes(recipes, args.get("query"))
    return {"recipes": [{"id": r["id"], "title": r.get("edited_title") or r.get("title") or "Recipe"}
                        for r in matches], "matches": len(matches)}


def get_recipe(args):
    from .thanksgiving.router import local_library_recipe

    recipe = local_library_recipe(shopping._state["db"], whole_number(args.get("recipe_id"), "recipe_id"))
    if not recipe:
        raise ToolError(f"There's no recipe {args.get('recipe_id')} in the library.")
    recipe_id = recipe["source_meal_id"]
    return {"id": recipe_id, "title": recipe["name"], "ingredients": recipe["ingredients_text"],
            "instructions": recipe["instructions_text"], "make_ahead": recipe.get("notes") or "",
            "my_cooking_note": CookbookStore(shopping._state["db"]).cooking_note("meal", recipe_id),
            "maintenance": CookbookStore(shopping._state["db"]).maintenance("meal", recipe_id)}


def claim_recipe_maintenance(args):
    if args.get("confirmed") is not True:
        raise ToolError("Confirm that the cook explicitly asked to claim this recipe.")
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    try:
        state = CookbookStore(shopping._state["db"]).claim_maintenance("meal", recipe_id)
    except (MaintenanceError, MaintenanceConflict) as exc:
        raise ToolError(str(exc)) from None
    return {"recipe_id": recipe_id, "maintenance": state}


def reconcile_my_recipe_maintenance(args):
    """Preview first; apply only the exact set the signed-in cook explicitly approved."""
    recipe_ids = args.get("keep_recipe_ids")
    if not isinstance(recipe_ids, list):
        raise ToolError("keep_recipe_ids must be a list of recipe IDs.")
    apply = args.get("apply") is True
    if apply and args.get("confirmed") is not True:
        raise ToolError("Applying this cleanup requires the cook's explicit confirmation.")
    try:
        return CookbookStore(shopping._state["db"]).reconcile_my_maintenance(recipe_ids, apply=apply)
    except (MaintenanceError, MaintenanceConflict) as exc:
        raise ToolError(str(exc)) from None


def correct_my_recipe_maintainer_name(args):
    """Correct the signed-in maintainer's account name after explicit review."""
    from database import get_current_user_id

    if args.get("confirmed") is not True:
        raise ToolError("Correcting the maintainer name requires the cook's explicit confirmation.")
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    display_name = " ".join(str(args.get("display_name") or "").split())[:80]
    if not display_name:
        raise ToolError("display_name cannot be empty.")
    db = shopping._state["db"]
    user_id = get_current_user_id()
    store = CookbookStore(db)
    state = store.maintenance("meal", recipe_id, user_id)
    maintainer = store._conn().execute(
        "SELECT maintainer_user_id FROM recipe_maintenance WHERE recipe_kind='meal' AND recipe_id=?",
        (recipe_id,),
    ).fetchone()
    if not user_id or not state or not maintainer or maintainer["maintainer_user_id"] != user_id:
        raise ToolError("Only this recipe's current maintainer can correct their displayed name.")
    db.connect().execute(
        "UPDATE users SET display_name=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (display_name, user_id),
    )
    db._commit()
    return {"recipe_id": recipe_id, "maintainer_name": display_name}


def save_cooking_note(args):
    db = shopping._state["db"]
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    store = CookbookStore(db)
    if not store.save_cooking_note("meal", recipe_id, args.get("note") or ""):
        raise ToolError(f"There's no recipe {recipe_id} in this cook's library.")
    return {"recipe_id": recipe_id, "my_cooking_note": store.cooking_note("meal", recipe_id)}


def share_recipe(args):
    db = shopping._state["db"]
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    recipe = db.get_recipe_complete_meal(recipe_id)
    target = db.get_user_by_email(str(args.get("recipient_email") or ""))
    if not recipe or not target or not db.share_recipe("meal", recipe_id, target["id"], "view"):
        raise ToolError("That recipe cannot be shared with that Kitchen account.")
    return {"recipe_id": recipe_id, "shared_with": target["display_name"], "permission": "view"}


def revoke_recipe_share(args):
    db = shopping._state["db"]
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    target = db.get_user_by_email(str(args.get("recipient_email") or ""))
    if not target or not db.unshare_recipe("meal", recipe_id, target["id"]):
        raise ToolError("There is no owner-controlled share to revoke for that Kitchen account.")
    return {"recipe_id": recipe_id, "revoked_for": target["display_name"]}


def propose_recipe_change(args):
    from core.connector.chat import REQUEST

    changes = {"title": args.get("title"), "ingredients_text": args.get("ingredients"),
               "instructions_text": args.get("instructions")}
    card = recipe_changes.propose(shopping._state["db"], args.get("recipe_id"), changes, args.get("reason") or "",
                                  request=REQUEST.get())
    return dict(card, review_link=site_url(card["open_url"]))


def recipe_history(args):
    changes = recipe_changes.history(shopping._state["db"], whole_number(args.get("recipe_id"), "recipe_id"))
    return {"changes": [{k: c[k] for k in ("id", "when", "summary", "request", "before", "after")} for c in changes[:10]]}


def _taste():
    return TasteStore(shopping._state["db"])


def _taste_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def taste_profile(args):
    return _taste_call(_taste().profile)


def set_taste(args):
    store = _taste()
    if args.get("household_size") is not None:
        _taste_call(store.set_household, args["household_size"])
    if args.get("category"):
        if args.get("forget"):
            store.forget_pref(args["category"], args.get("value"))
        else:
            _taste_call(store.set_pref, args["category"], args.get("value"), args.get("stance"))
    return _taste_call(store.profile)


def record_cook_feedback(args):
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    if _taste_call(_taste().record_feedback, recipe_id, args.get("rating"), bool(args.get("cooked")),
                   args.get("change_note") or "") is None:
        raise ToolError(f"There's no recipe {recipe_id} in this cook's library.")
    return {"recipe_id": recipe_id, "saved": True}


def recommend_recipes(args):
    return _taste_call(_taste().recommend, args.get("max_minutes"), args.get("equipment"), args.get("servings"),
                       args.get("limit") or 10)


def recommend_meal_plan(args):
    """A contextual weekly suggestion; the cook still confirms it on Kitchen's plan page."""
    count = max(1, min(int(args.get("count") or 7), 21))
    ranking = _taste_call(_taste().recommend, args.get("max_minutes"), args.get("equipment"),
                          args.get("servings"), 50)
    scores = {row["recipe_id"]: row["score"] for row in ranking["recommendations"]}
    hard_excluded = [row["recipe_id"] for row in ranking["excluded"]]
    planner = PlannerStore(shopping._state["db"])
    meals = [dict(row) for row in shopping._state["db"].get_recipe_complete_meals()]
    picked = rank_meals(meals, planner.history(), planner.feedback(), count,
                        personal_scores=scores, hard_excluded=hard_excluded)
    by_id = {row["recipe_id"]: row for row in ranking["recommendations"]}
    return {"model": ranking["model"],
            "meals": [by_id[meal["id"]] for meal in picked if meal["id"] in by_id],
            "context": ranking["context"], "excluded": ranking["excluded"],
            "budget": {"scored": False,
                       "reason": "Kitchen has no recipe price data, so Dieter will not guess whether this fits a budget."},
            "next_step": "This is a suggestion only. Review and confirm the week in Kitchen before anything is added."}


def adapt_preview(args):
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    preview = _taste_call(_taste().adapt_preview, recipe_id)
    if not preview:
        raise ToolError(f"There's no recipe {recipe_id} in this cook's library.")
    return preview


def save_adapted_variation(args):
    recipe_id = whole_number(args.get("recipe_id"), "recipe_id")
    copy_id = _taste_call(_taste().save_adapted, recipe_id, args.get("ingredients"), args.get("instructions"),
                          args.get("title") or "", args.get("confirmed") is True)
    if copy_id is None:
        raise ToolError(f"There's no recipe {recipe_id} in this cook's library.")
    return {"variation_id": copy_id, "source_recipe_id": recipe_id, "source_changed": False}


def create_recipe(args):
    """Create a new private recipe in the signed-in cook's cookbook from pasted or dictated text."""
    title = str(args.get("title") or "").strip()[:200]
    ingredients = str(args.get("ingredients") or "").strip()[:12000]
    instructions = str(args.get("instructions") or "").strip()[:12000]
    source = str(args.get("source") or "").strip()[:200]
    source_url = str(args.get("source_url") or "").strip()[:500]
    if not title:
        raise ToolError("A recipe title is required.")
    if not ingredients:
        raise ToolError("At least one ingredient line is required.")
    if source_url and not source_url.lower().startswith(("http://", "https://")):
        raise ToolError("source_url must start with http:// or https://.")
    db = shopping._state["db"]
    meal_id = db.create_saved_recipe_meal(title, ingredients, instructions, visibility="private")
    if source or source_url:
        db.update_recipe_complete_meal_attribution(meal_id, source_attribution=source, source_url=source_url)
    CookbookStore(db).sync()
    return {
        "recipe_id": meal_id,
        "title": title,
        "visibility": "private",
        "url": site_url(f"/apps/recipes/meals/{meal_id}"),
    }


# How Dieter's chat (core/connector/chat.py) should use these tools.
CHAT_NOTES = """Kitchen: the person's recipe library, meal plan and everyday shopping lists (kitchen_ tools). Recipe ids
are in recipe page addresses (/apps/recipes/meals/<id>). When they paste, type, or dictate a new recipe to save, call
kitchen_create_recipe to add it privately to their cookbook. To change a library recipe, read it (kitchen_get_recipe),
then call kitchen_propose_recipe_change with the full new text of each part you change (edited from the current text)
and a short reason; it shows a review card. To undo a saved change, read kitchen_recipe_history and propose the old text.
The Thanksgiving planner has its own chat on its pages; for Thanksgiving recipe changes, open the dish there."""

# Proposal tools only Dieter's own chat offers (they show a review card); other chats don't get them.
PROPOSAL_TOOLS = ("kitchen_propose_recipe_change", "kitchen_recipe_history")


def thanksgiving_archive(args):
    from database import get_current_user_id

    from . import thanksgiving_archive as archive
    return archive.summary(get_current_user_id())


def save_thanksgiving_recipe(args):
    from database import get_current_user_id

    from . import thanksgiving_archive as archive
    try:
        return archive.save_to_recipes(get_current_user_id(), args.get("dish"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def reconcile_thanksgiving_recipes(args):
    """Compare privately, then link only the exact matches the cook explicitly reviewed."""
    from database import get_current_user_id

    from . import thanksgiving_archive as archive
    apply = bool(args.get("apply"))
    matches = args.get("matches") or []
    if apply and not matches:
        raise ToolError("Applying reconciliation requires reviewed dish and recipe matches.")
    reviewed = {item["dish_id"]: item["recipe_id"] for item in matches} if apply else None
    try:
        return archive.reconcile_recipes(get_current_user_id(), reviewed)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def savers():
    db = shopping._state["db"]
    return {recipe_changes.KIND: lambda proposal_id: recipe_changes.save(db, proposal_id)}


def pending():
    return recipe_changes.pending_cards(shopping._state["db"])


LIST_ID = {"list_id": {"type": "integer", "description": "From kitchen_list_shopping_lists."}}


def tools():
    return KitchenToolSet("kitchen", [
        Tool("kitchen_list_shopping_lists", "Shopping lists",
             "The person's Kitchen shopping lists, "
             "newest first, with how many items are left.", list_lists,
             {"finished": {"type": "boolean", "description": "true for finished lists instead of active ones."}},
             read_only=True),
        Tool("kitchen_get_shopping_list", "Read a shopping list",
             "Every item on a list by aisle: key (use it to check off or remove), name, amount to buy, which meals "
             "it's for, whether it's checked, and whether it was typed in.", get_list, LIST_ID, ("list_id",),
             read_only=True),
        Tool("kitchen_week_list", "This week's grocery items",
             "The unchecked items to buy from the newest active Kitchen shopping list, as plain name, amount and "
             "aisle fields. Items marked Have it are omitted. Use this when filling a grocery cart in another "
             "service; the person still reviews and checks out there.", week_list, {}, read_only=True),
        Tool("kitchen_add_items", "Add to a shopping list",
             "Add typed-in items to a list, e.g. [\"2 lemons\", \"foil\"].", add_items,
             dict(LIST_ID, items=STRINGS), ("list_id", "items")),
        Tool("kitchen_check_items", "Check off items",
             "Mark items bought (checked true, the default) or not bought (false).", check_items,
             dict(LIST_ID, keys=STRINGS, checked={"type": "boolean"}), ("list_id", "keys")),
        Tool("kitchen_remove_items", "Remove typed-in items",
             "Delete typed-in items from a list, or send items another app put here (from_app) back to that app's list. "
             "Items that come from a meal's recipe can't be removed, only checked.",
             remove_items, dict(LIST_ID, keys=STRINGS), ("list_id", "keys"), destructive=True),
        Tool("kitchen_create_shopping_list", "New shopping list",
             "Start a new list, optionally with typed-in items.", create_list,
             {"title": {"type": "string"}, "items": STRINGS}),
        Tool("kitchen_finish_shopping_list", "Finish a shopping trip",
             "Mark a list done. Items in carry_over (keys of things they couldn't get) go onto a new list for the "
             "next trip, which is returned.", finish_list,
             dict(LIST_ID, carry_over=STRINGS, new_title={"type": "string"}), ("list_id",)),
        Tool("kitchen_thanksgiving_archive", "Thanksgiving 2026 (archived)",
             "Thanksgiving 2026 is over and archived read-only: the menu by course, dinner time and the page that "
             "shows each dish's recipe and how the days were planned. Nothing in it can be changed.",
             thanksgiving_archive, {}, read_only=True),
        Tool("kitchen_save_thanksgiving_recipe", "Save a Thanksgiving dish to the recipes",
             "Copy one dish from the Thanksgiving 2026 archive into the Kitchen recipe library, at the size it was "
             "cooked. Only when he asks. Saving the same dish again returns the recipe already saved.",
             save_thanksgiving_recipe, {"dish": {"type": "string", "description": "Dish id or part of its name."}},
             ("dish",)),
        Tool("kitchen_reconcile_thanksgiving_recipes", "Reconcile Thanksgiving recipes",
             "Privately dry-run exact matches between cooked Thanksgiving dishes and this cook's existing recipes. "
             "Apply only after review, with the exact dish and recipe pairs returned by the dry run. This creates "
             "stable links; it does not copy, publish, edit, transfer, or expose recipes.",
             reconcile_thanksgiving_recipes,
             {"apply": {"type": "boolean"}, "matches": {"type": "array", "items": {"type": "object",
              "properties": {"dish_id": {"type": "integer"}, "recipe_id": {"type": "integer"}},
              "required": ["dish_id", "recipe_id"]}}}),
        Tool("kitchen_search_recipes", "Find recipes",
             "Search the recipe library by words in the title (empty query lists them all).", search_recipes,
             {"query": {"type": "string"}}, read_only=True),
        Tool("kitchen_get_recipe", "Read a recipe",
             "A library recipe's ingredients, instructions, make-ahead notes and this cook's private note.", get_recipe,
             {"recipe_id": {"type": "integer"}}, ("recipe_id",), read_only=True),
        Tool("kitchen_create_recipe", "Save a new recipe",
             "Save a brand-new recipe privately to this cook's cookbook from pasted or dictated text. "
             "Put one ingredient per line and one step per line. Never invents recipes they didn't ask to save.",
             create_recipe,
             {"title": {"type": "string", "description": "Recipe title."},
              "ingredients": {"type": "string", "description": "Ingredient list, one per line."},
              "instructions": {"type": "string", "description": "Cooking steps, one per line."},
              "source": {"type": "string", "description": "Optional source or author credit."},
              "source_url": {"type": "string", "description": "Optional http(s) URL where the recipe came from."}},
             ("title", "ingredients")),
        Tool("kitchen_claim_recipe_maintenance", "Claim a recipe to maintain",
             "Claim an eligible unclaimed recipe only after the cook explicitly confirms. This changes no source, "
             "visibility, contents, ownership, or sharing.", claim_recipe_maintenance,
             {"recipe_id": {"type": "integer"}, "confirmed": {"type": "boolean"}},
             ("recipe_id", "confirmed")),
        Tool("kitchen_reconcile_my_recipe_maintenance", "Reconcile my maintained recipes",
             "Preview or explicitly apply one exact set of recipes this cook maintains. Recipes outside the set "
             "become eligible for another cook to claim. Source credit, ownership, access, recipe content, public "
             "links, cookbook sharing defaults and per-recipe privacy choices are unchanged.",
             reconcile_my_recipe_maintenance,
             {"keep_recipe_ids": {"type": "array", "items": {"type": "integer"}},
              "apply": {"type": "boolean"}, "confirmed": {"type": "boolean"}},
             ("keep_recipe_ids", "apply")),
        Tool("kitchen_correct_my_recipe_maintainer_name", "Correct my recipe maintainer name",
             "Correct the signed-in cook's account name shown as the maintainer of a recipe they currently maintain. "
             "Use only after they explicitly confirm the exact spelling; recipe contents, ownership, access and "
             "sharing are unchanged.", correct_my_recipe_maintainer_name,
             {"recipe_id": {"type": "integer"}, "display_name": {"type": "string"},
              "confirmed": {"type": "boolean"}},
             ("recipe_id", "display_name", "confirmed")),
        Tool("kitchen_save_cooking_note", "Save my cooking note",
             "Save or replace this cook's private note for a visible recipe. It is never shared with other cooks.",
             save_cooking_note, {"recipe_id": {"type": "integer"}, "note": {"type": "string"}},
             ("recipe_id", "note")),
        Tool("kitchen_share_recipe", "Share a recipe",
             "Give one existing Kitchen account view-only access to a recipe the person owns, only when asked.",
             share_recipe, {"recipe_id": {"type": "integer"}, "recipient_email": {"type": "string"}},
             ("recipe_id", "recipient_email")),
        Tool("kitchen_revoke_recipe_share", "Revoke recipe access",
             "Immediately remove one Kitchen account's access to a recipe the person owns, only when asked.",
             revoke_recipe_share,
             {"recipe_id": {"type": "integer"}, "recipient_email": {"type": "string"}},
             ("recipe_id", "recipient_email"), destructive=True),
        Tool("kitchen_taste_profile", "My taste profile",
             "This cook's own stated tastes (explicit) and guesses from their ratings (inferred), plus the ranking "
             "model's version and weights. Never includes other cooks' data or private notes.", taste_profile, {},
             read_only=True),
        Tool("kitchen_set_taste", "Set or forget a taste",
             "Record a preference the cook states: category ingredient (like, dislike, exclude = hard, e.g. allergy), "
             "cuisine (like, dislike) or equipment (have); forget=true removes it. household_size sets servings. "
             "Only what they say; never guess an exclusion.", set_taste,
             {"category": {"type": "string"}, "value": {"type": "string"}, "stance": {"type": "string"},
              "forget": {"type": "boolean"}, "household_size": {"type": "integer"}}),
        Tool("kitchen_record_cook_feedback", "Record how a recipe went",
             "Record that the cook made a recipe, rated it 1-5, or changed something (change_note). Used only for "
             "their own recommendations.", record_cook_feedback,
             {"recipe_id": {"type": "integer"}, "rating": {"type": "integer"}, "cooked": {"type": "boolean"},
              "change_note": {"type": "string"}}, ("recipe_id",)),
        Tool("kitchen_recommend_recipes", "Recommend recipes for me",
             "Rank the recipes this cook can view with a transparent, reproducible score from only their own ratings, "
             "favorites, cooks, recency, tastes and context (max_minutes, equipment, servings). Each result lists its "
             "components and reasons; hard exclusions are removed and listed. No model judgment.", recommend_recipes,
             {"max_minutes": {"type": "integer"}, "equipment": STRINGS, "servings": {"type": "integer"},
              "limit": {"type": "integer"}}, read_only=True),
        Tool("kitchen_recommend_meal_plan", "Recommend my meal plan",
             "Suggest a varied week from this cook's own ratings, feedback, tastes and context. Recent meals and hard "
             "exclusions stay out. Budget is explicitly unscored until Kitchen has price data. This saves nothing; "
             "the cook reviews and confirms the week in Kitchen.", recommend_meal_plan,
             {"count": {"type": "integer"}, "max_minutes": {"type": "integer"}, "equipment": STRINGS,
              "servings": {"type": "integer"}, "budget": {"type": "number"}}, read_only=True),
        Tool("kitchen_adapt_recipe_preview", "Preview a recipe adapted to me",
             "Show how a visible recipe could be adapted to this cook's exclusions, dislikes and household size. "
             "Saves nothing and never changes the original.", adapt_preview, {"recipe_id": {"type": "integer"}},
             ("recipe_id",), read_only=True),
        Tool("kitchen_save_adapted_variation", "Save my adapted variation",
             "Only after the cook confirms (confirmed=true): save their edited text as a private variation they own, "
             "attributed to the original author. The source recipe is never changed.", save_adapted_variation,
             {"recipe_id": {"type": "integer"}, "title": {"type": "string"}, "ingredients": {"type": "string"},
              "instructions": {"type": "string"}, "confirmed": {"type": "boolean"}}, ("recipe_id", "confirmed")),
        Tool("kitchen_propose_recipe_change", "Propose a recipe change",
             "Suggest a change to a library recipe. Nothing is saved: the person gets a review card (old and new "
             "lines) and saves it themselves. Give the full new text of each part you change.", propose_recipe_change,
             {"recipe_id": {"type": "integer"}, "title": {"type": "string"},
              "ingredients": {"type": "string", "description": "The full new ingredient list, one per line."},
              "instructions": {"type": "string", "description": "The full new steps, one per line."},
              "reason": {"type": "string", "description": "One short sentence: what changes and why."}},
             ("recipe_id", "reason")),
        Tool("kitchen_recipe_history", "Recipe history",
             "Saved changes to a library recipe, newest first, with the text before and after each.", recipe_history,
             {"recipe_id": {"type": "integer"}}, ("recipe_id",), read_only=True),
    ])
