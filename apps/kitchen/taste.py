"""Personal taste: explicit preferences, cooking feedback and a transparent recipe ranking (Studio #263).

Everything here is deterministic arithmetic over one cook's own data. No model is called, so nothing a cook
records can reach another account or a prompt. Notes (cookbooks.py) are never read. Weights are versioned in
MODEL; every score returns each component's value, weight and contribution so it can be explained.
"""

import math
import re
from datetime import datetime, timezone

from database import get_current_user_id

from .cookbooks import CookbookStore

MODEL = {
    "version": "taste-v2",
    # Weights of each component in the final score. Each component is in [-1, 1].
    "weights": {"rating": 0.35, "cooked": 0.15, "favorite": 0.20, "ingredients": 0.15,
                "cuisine": 0.05, "context": 0.10, "maintenance": 0.05},
    "prior_strength": 3.0,    # k: this many "neutral" cooks of pseudo-evidence pull small samples to 0
    "half_life_days": 180.0,  # older feedback counts for half as much every half_life_days
    "cooked_k": 3.0,          # successful cooks c give c / (c + cooked_k)
    "inferred_weight": 0.5,   # inferred ingredient taste counts half as much as a stated one
    "inferred_min_recipes": 3,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_taste_prefs (
    user_id INTEGER NOT NULL REFERENCES users(id),
    category TEXT NOT NULL,
    value TEXT NOT NULL,
    stance TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, category, value)
);
CREATE TABLE IF NOT EXISTS kitchen_cook_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    recipe_id INTEGER NOT NULL,
    rating INTEGER,
    cooked INTEGER NOT NULL DEFAULT 0,
    change_note TEXT NOT NULL DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS kitchen_cook_events_user ON kitchen_cook_events(user_id, recipe_id);
CREATE TABLE IF NOT EXISTS kitchen_taste_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    household_size INTEGER
);
"""

CATEGORIES = {"ingredient": ("like", "dislike", "exclude"), "cuisine": ("like", "dislike"),
              "equipment": ("have",)}
STOPWORDS = set("""a an and or of the to for with in on at fresh freshly large small medium chopped diced minced sliced
ground whole optional taste cup cups tablespoon tablespoons teaspoon teaspoons tbsp tsp oz ounce ounces lb lbs pound
pounds can cans clove cloves pinch dash plus more divided finely roughly cut into about each pieces piece inch
cooked uncooked extra good quality such as like your any""".split())
EQUIPMENT = ("oven", "slow cooker", "instant pot", "pressure cooker", "grill", "air fryer", "microwave", "blender",
             "food processor", "stand mixer", "dutch oven", "skillet", "stovetop", "rice cooker")
SAFETY_NOTE = ("Exclusions are matched against recipe text only. Dieter cannot confirm a recipe is safe for an "
               "allergy; read labels and ingredient lists yourself.")


def _now():
    return datetime.now(timezone.utc)


def _age_days(stamp):
    try:
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max((_now() - then).total_seconds() / 86400, 0.0)
    except ValueError:
        return 0.0


def _norm(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())[:60]


def tokens(text):
    """Ingredient-like words in a block of lines (no quantities, units or filler)."""
    found = set()
    for word in re.findall(r"[a-z]+", str(text or "").lower()):
        if len(word) > 2 and word not in STOPWORDS:
            found.add(word[:-1] if word.endswith("s") and len(word) > 3 else word)
    return found


def _mentions(text, value):
    value = _norm(value)
    if not value:
        return False
    words = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in re.findall(r"[a-z]+", value)]
    hay = re.findall(r"[a-z]+", str(text or "").lower())
    hay = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in hay]
    return any(hay[i:i + len(words)] == words for i in range(len(hay) - len(words) + 1))


def shrink(total, weight, k):
    """Bayesian shrinkage toward a neutral 0 prior: (sum of evidence) / (evidence weight + k)."""
    return total / (weight + k)


class TasteStore:
    def __init__(self, db):
        self.db = db
        self.cookbooks = CookbookStore(db)
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    @staticmethod
    def _user(user_id):
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            raise ValueError("Sign in to use personal taste.")
        return user_id

    # -- explicit facts the cook states -------------------------------------------------------------------
    def set_pref(self, category, value, stance, user_id=None):
        user_id = self._user(user_id)
        value = _norm(value)
        if category not in CATEGORIES or stance not in CATEGORIES[category] or not value:
            raise ValueError("Use category ingredient (like, dislike, exclude), cuisine (like, dislike) "
                             "or equipment (have), with a value.")
        conn = self._conn()
        conn.execute(
            """INSERT INTO kitchen_taste_prefs (user_id, category, value, stance, updated_at)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(user_id, category, value) DO UPDATE SET stance = excluded.stance,
               updated_at = CURRENT_TIMESTAMP""",
            (user_id, category, value, stance),
        )
        self.db._commit()

    def forget_pref(self, category, value, user_id=None):
        user_id = self._user(user_id)
        cursor = self._conn().execute(
            "DELETE FROM kitchen_taste_prefs WHERE user_id = ? AND category = ? AND value = ?",
            (user_id, category, _norm(value)))
        self.db._commit()
        return cursor.rowcount > 0

    def set_household(self, size, user_id=None):
        user_id = self._user(user_id)
        size = int(size)
        if not 1 <= size <= 30:
            raise ValueError("Household size must be 1 to 30.")
        self._conn().execute(
            """INSERT INTO kitchen_taste_settings (user_id, household_size) VALUES (?, ?)
               ON CONFLICT(user_id) DO UPDATE SET household_size = excluded.household_size""", (user_id, size))
        self.db._commit()

    def prefs(self, user_id=None):
        user_id = self._user(user_id)
        rows = self._conn().execute(
            "SELECT category, value, stance FROM kitchen_taste_prefs WHERE user_id = ? ORDER BY category, value",
            (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def household(self, user_id=None):
        row = self._conn().execute("SELECT household_size FROM kitchen_taste_settings WHERE user_id = ?",
                                   (self._user(user_id),)).fetchone()
        return row["household_size"] if row else None

    # -- cooking feedback ---------------------------------------------------------------------------------
    def record_feedback(self, recipe_id, rating=None, cooked=False, change_note="", user_id=None):
        """Store this cook's feedback. Only for a recipe they can view; never visible to anyone else."""
        user_id = self._user(user_id)
        if not self.cookbooks.can_view("meal", recipe_id, user_id):
            return None
        if rating is not None:
            rating = int(rating)
            if not 1 <= rating <= 5:
                raise ValueError("Rating is 1 to 5.")
        cursor = self._conn().execute(
            """INSERT INTO kitchen_cook_events (user_id, recipe_id, rating, cooked, change_note)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, recipe_id, rating, 1 if cooked or rating else 0, str(change_note or "").strip()[:500]))
        self.db._commit()
        return cursor.lastrowid

    def _events(self, user_id):
        rows = self._conn().execute(
            "SELECT recipe_id, rating, cooked, created_at FROM kitchen_cook_events WHERE user_id = ?",
            (user_id,)).fetchall()
        by_recipe = {}
        for row in rows:
            by_recipe.setdefault(row["recipe_id"], []).append(dict(row))
        return by_recipe

    # -- ranking ------------------------------------------------------------------------------------------
    def _recipe_evidence(self, events):
        """Return (shrunk rating in [-1,1], effective weight, successful cooks, latest age in days)."""
        total = weight = 0.0
        cooks = 0
        for event in events:
            decay = 0.5 ** (_age_days(event["created_at"]) / MODEL["half_life_days"])
            if event["rating"]:
                total += decay * (event["rating"] - 3) / 2
                weight += decay
            if event["cooked"] and (not event["rating"] or event["rating"] >= 4):
                cooks += 1
        ages = [_age_days(e["created_at"]) for e in events]
        return shrink(total, weight, MODEL["prior_strength"]), weight, cooks, (min(ages) if ages else None)

    def infer_ingredients(self, meals, events, user_id):
        """Inferred ingredient taste: words in at least N rated recipes, shrunk. Weak and always labelled inferred."""
        stats = {}
        for meal in meals:
            evidence = self._recipe_evidence(events.get(meal["id"], []))
            if evidence[1] <= 0:
                continue
            raw = evidence[0] * (evidence[1] + MODEL["prior_strength"]) / evidence[1]  # undo shrink: mean in [-1,1]
            for word in tokens(meal["ingredients_text"]):
                entry = stats.setdefault(word, [0.0, 0.0, 0])
                entry[0] += raw * evidence[1]
                entry[1] += evidence[1]
                entry[2] += 1
        explicit = {p["value"] for p in self.prefs(user_id) if p["category"] == "ingredient"}
        inferred = []
        for word, (total, weight, count) in stats.items():
            if count < MODEL["inferred_min_recipes"] or word in explicit:
                continue
            value = shrink(total, weight, MODEL["prior_strength"])
            if abs(value) >= 0.25:
                inferred.append({"value": word, "lean": "like" if value > 0 else "dislike",
                                 "strength": round(value, 3), "based_on_recipes": count, "source": "inferred"})
        return sorted(inferred, key=lambda i: -abs(i["strength"]))[:15]

    @staticmethod
    def _recipe_facts(meal):
        text = f"{meal['ingredients_text'] or ''}\n{meal['instructions_text'] or ''}"
        minutes = [int(m) for m in re.findall(r"(\d+)\s*(?:minutes|mins|min)\b", text.lower())]
        hours = [int(h) for h in re.findall(r"(\d+)\s*(?:hours|hrs|hour|hr)\b", text.lower())]
        serves = re.search(r"(?:serves|servings?|yield[s]?|makes)\s*:?\s*(\d+)", text.lower())
        return {"minutes": sum(minutes) + 60 * sum(hours) if (minutes or hours) else None,
                "serves": int(serves.group(1)) if serves else None,
                "equipment": [e for e in EQUIPMENT if e in text.lower()]}

    def _context(self, facts, equipment, max_minutes, servings):
        """Contextual fit in [-1, 1] plus the reasons; unknown facts stay neutral and are reported."""
        parts, notes = [], []
        if max_minutes and facts["minutes"] is not None:
            parts.append(1.0 if facts["minutes"] <= max_minutes else -min(facts["minutes"] / max_minutes - 1, 1))
        elif max_minutes:
            notes.append("No cooking time found in the recipe, so time was not scored.")
        if equipment and facts["equipment"]:
            missing = [e for e in facts["equipment"] if e not in equipment]
            parts.append(-1.0 if missing else 1.0)
            if missing:
                notes.append("Needs " + ", ".join(missing) + " (not in your equipment).")
        if servings and facts["serves"]:
            parts.append(1.0 - min(abs(facts["serves"] - servings) / max(servings, 1), 2.0))
        elif servings:
            notes.append("No serving count found in the recipe, so servings were not scored.")
        return (sum(parts) / len(parts) if parts else 0.0), notes, bool(parts)

    def score(self, meal, context, prefs, events, inferred, favorite_ids, user_id):
        weights = MODEL["weights"]
        text = f"{meal['title']}\n{meal['ingredients_text'] or ''}"
        ingredients = [p for p in prefs if p["category"] == "ingredient"]
        # Hard exclusions come first and are never traded against anything else.
        hits = [p["value"] for p in ingredients if p["stance"] == "exclude" and _mentions(text, p["value"])]
        base = {"recipe_id": meal["id"], "title": meal["title"], "model": MODEL["version"]}
        if hits:
            return dict(base, excluded=True, score=None, why=[f"Excluded: mentions {', '.join(hits)}."],
                        components=[], note=SAFETY_NOTE)
        rating, weight, cooks, last_age = self._recipe_evidence(events.get(meal["id"], []))
        components, why = [], []

        def add(name, value, source, reason):
            components.append({"name": name, "value": round(value, 3), "weight": weights[name],
                               "contribution": round(value * weights[name], 4), "source": source, "reason": reason})
            if abs(value) > 0.05:
                why.append(reason)

        if weight:
            add("rating", rating, "explicit", f"Your ratings, shrunk for a small sample (evidence {weight:.1f}).")
        else:
            add("rating", 0.0, "none", "No ratings from you yet.")
        add("cooked", cooks / (cooks + MODEL["cooked_k"]) if cooks else 0.0, "explicit",
            f"You cooked it successfully {cooks} time(s)." if cooks else "Not cooked yet.")
        pinned = meal["id"] in favorite_ids
        add("favorite", 1.0 if pinned else 0.0, "explicit", "You marked it a favorite." if pinned else "Not a favorite.")
        # ingredient taste: explicit counts fully, inferred at inferred_weight
        like = dislike = 0.0
        for p in ingredients:
            if p["stance"] != "exclude" and _mentions(text, p["value"]):
                like += 1.0 if p["stance"] == "like" else 0
                dislike += 1.0 if p["stance"] == "dislike" else 0
        for inf in inferred:
            if _mentions(text, inf["value"]):
                like += MODEL["inferred_weight"] if inf["lean"] == "like" else 0
                dislike += MODEL["inferred_weight"] if inf["lean"] == "dislike" else 0
        ing = shrink(like - dislike, 0, MODEL["prior_strength"] / 2) if (like or dislike) else 0.0
        used_inferred = any(_mentions(text, i["value"]) for i in inferred)
        add("ingredients", ing, "explicit+inferred" if used_inferred else "explicit",
            f"Ingredient tastes: {like:g} liked, {dislike:g} disliked matches.")
        cuisine = 0.0
        for p in prefs:
            if p["category"] == "cuisine" and _mentions(text, p["value"]):
                cuisine += 1 if p["stance"] == "like" else -1
        add("cuisine", max(-1.0, min(cuisine, 1.0)), "explicit", "Cuisine preference matches." if cuisine else
            "No cuisine preference applies.")
        facts = self._recipe_facts(meal)
        ctx, notes, scored = self._context(facts, context["equipment"], context["max_minutes"], context["servings"])
        add("context", ctx, "context", "Fits the time, equipment and servings you gave." if ctx > 0.05 else
            ("Does not fit the time, equipment or servings you gave." if ctx < -0.05 else "No context to score."))
        maintenance = self.cookbooks.maintenance("meal", meal["id"], user_id) or {}
        owned = self.cookbooks.is_owner("meal", meal["id"], user_id)
        prominence = (0.6 if maintenance.get("status") == "maintained" else 0.0) + (0.4 if owned else 0.0)
        add("maintenance", prominence, "recipe", "This is your maintained recipe." if owned else
            ("An active cook maintains this recipe." if prominence else "This recipe is currently unclaimed."))
        total = sum(c["contribution"] for c in components)
        confidence = (weight / (weight + MODEL["prior_strength"]) + cooks / (cooks + MODEL["cooked_k"])
                      + (1 if pinned else 0) + (1 if like or dislike else 0)) / 4
        return dict(base, excluded=False, score=round(total, 4), confidence=round(min(confidence, 1.0), 2),
                    why=why or ["No history for this recipe yet: score is neutral."], components=components,
                    notes=notes, favorite=pinned,
                    low_confidence=confidence < 0.25)

    def recommend(self, max_minutes=None, equipment=None, servings=None, limit=10, user_id=None):
        """Rank the recipes this cook can view, using only this cook's own data. Reproducible: same data, same order."""
        user_id = self._user(user_id)
        meals = [m for m in self.db.get_recipe_complete_meals()]
        events = self._events(user_id)
        prefs = self.prefs(user_id)
        owned_equipment = {p["value"] for p in prefs if p["category"] == "equipment"}
        context = {"max_minutes": max_minutes, "servings": servings or self.household(user_id),
                   "equipment": ({_norm(e) for e in equipment} if equipment else owned_equipment)}
        favorite_ids = {m["id"] for m in meals if m["is_favorite"]}
        inferred = self.infer_ingredients(meals, events, user_id)
        results = [self.score(m, context, prefs, events, inferred, favorite_ids, user_id) for m in meals]
        ranked = sorted([r for r in results if not r["excluded"]], key=lambda r: (-r["score"], r["recipe_id"]))
        excluded = [{"recipe_id": r["recipe_id"], "title": r["title"], "why": r["why"]} for r in results if r["excluded"]]
        sparse = not prefs and not events and not favorite_ids
        return {"model": MODEL["version"], "recommendations": ranked[:max(1, min(int(limit), 50))],
                "excluded": excluded, "inferred_preferences": inferred, "context": {
                    "max_minutes": max_minutes, "servings": context["servings"],
                    "equipment": sorted(context["equipment"])},
                "sparse_profile": sparse,
                "note": ("Not much recorded yet, so every score is near neutral. Rate a few recipes or state "
                         "preferences to sharpen it." if sparse else "") + " " + SAFETY_NOTE}

    # -- adaptation preview -------------------------------------------------------------------------------
    def adapt_preview(self, recipe_id, user_id=None):
        """Show what would change for this cook. Changes nothing; the cook confirms any save."""
        user_id = self._user(user_id)
        if not self.cookbooks.can_view("meal", recipe_id, user_id):
            return None
        meal = self.db.get_recipe_complete_meal(recipe_id)
        if not meal:
            return None
        prefs = self.prefs(user_id)
        lines = [ln for ln in str(meal["ingredients_text"] or "").splitlines() if ln.strip()]
        suggestions = []
        for line in lines:
            for p in prefs:
                if p["category"] == "ingredient" and p["stance"] in ("exclude", "dislike") and _mentions(line, p["value"]):
                    suggestions.append({"line": line.strip(), "ingredient": p["value"],
                                        "hard_exclusion": p["stance"] == "exclude",
                                        "suggestion": f"Remove or replace '{p['value']}' (you choose the replacement)."})
        facts = self._recipe_facts(meal)
        household = self.household(user_id)
        servings_note = ""
        if household and facts["serves"] and household != facts["serves"]:
            servings_note = (f"Recipe serves {facts['serves']}; your household is {household}, so scale amounts by "
                             f"{household / facts['serves']:.2f}.")
        owner = self.cookbooks.owner("meal", recipe_id)
        return {"recipe_id": recipe_id, "title": meal["title"], "attribution": owner["display_name"] if owner else "",
                "original_unchanged": True, "ingredients": "\n".join(lines),
                "instructions": meal["instructions_text"] or "", "suggestions": suggestions,
                "servings_note": servings_note,
                "next_step": "Nothing is saved. To keep a private adapted copy, confirm with your edited text.",
                "note": SAFETY_NOTE}

    def save_adapted(self, recipe_id, ingredients, instructions, title="", confirmed=False, user_id=None):
        """Save the cook's own adapted copy, only on explicit confirmation. The source recipe never changes."""
        user_id = self._user(user_id)
        if confirmed is not True:
            raise ValueError("Confirm to save: nothing is saved until you say so.")
        copy_id = self.cookbooks.copy_meal(recipe_id, user_id)
        if copy_id is None:
            return None
        conn = self._conn()
        conn.execute(
            """UPDATE recipe_complete_meals SET
               title = COALESCE(NULLIF(?, ''), title),
               ingredients_text = COALESCE(NULLIF(?, ''), ingredients_text),
               instructions_text = COALESCE(NULLIF(?, ''), instructions_text),
               updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?""",
            (str(title or "").strip(), str(ingredients or "").strip(), str(instructions or "").strip(), copy_id, user_id))
        self.db._commit()
        return copy_id

    def profile(self, user_id=None):
        user_id = self._user(user_id)
        meals = list(self.db.get_recipe_complete_meals())
        return {"model": MODEL, "explicit": [dict(p, source="explicit") for p in self.prefs(user_id)],
                "household_size": self.household(user_id),
                "inferred": self.infer_ingredients(meals, self._events(user_id), user_id),
                "note": "Explicit facts are what you told Dieter. Inferred tastes are guesses from your ratings, "
                        "count for less, and an explicit preference always overrides them."}
