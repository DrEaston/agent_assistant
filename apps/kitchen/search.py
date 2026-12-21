"""Small deterministic recipe search shared by Kitchen pages and connector tools."""

import re
import unicodedata


SYNONYM_GROUPS = (
    {"bread", "baking", "sourdough", "loaf"},
    {"chickpea", "garbanzo"},
    {"scallion", "green onion"},
    {"aubergine", "eggplant"},
    {"courgette", "zucchini"},
    {"cilantro", "coriander"},
)
WORD = re.compile(r"[a-z0-9]+")
MAINTAINED_BONUS = 8
OWNER_BONUS = 4


def normalize(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(WORD.findall(value))


def tokens(value):
    return normalize(value).split()


def _variants(term):
    variants = {term}
    for group in SYNONYM_GROUPS:
        if term in group:
            for phrase in group:
                variants.update(tokens(phrase))
    return variants


def _contains(words, variants):
    return any(word in variants or (word.endswith("s") and word[:-1] in variants) for word in words)


def _one_edit(left, right):
    """Whether two reasonably long words are at most one insertion, deletion or substitution apart."""
    if left == right:
        return True
    if min(len(left), len(right)) < 5 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    short, long = (left, right) if len(left) < len(right) else (right, left)
    i = j = differences = 0
    while i < len(short) and j < len(long):
        if short[i] == long[j]:
            i += 1
        else:
            differences += 1
            if differences > 1:
                return False
        j += 1
    return True


def _field(recipe, *names):
    return next((recipe.get(name) for name in names if recipe.get(name)), "")


def score_recipe(recipe, query):
    query_text = normalize(query)
    if not query_text:
        return 1
    title = normalize(_field(recipe, "display_title", "edited_title", "title"))
    title_words = title.split()
    ingredients = normalize(_field(recipe, "display_ingredients_text", "edited_ingredients_text", "ingredients_text"))
    ingredient_words = ingredients.split()
    category = normalize(_field(recipe, "category", "source_label", "tags"))
    category_words = category.split()
    if query_text == title:
        return 10000

    total = 0
    matched = 0
    strong_title_match = False
    for term in query_text.split():
        variants = _variants(term)
        if term in title_words:
            total += 500
            matched += 1
            strong_title_match = True
        elif _contains(title_words, variants):
            total += 260
            matched += 1
            strong_title_match = True
        elif any(_one_edit(term, word) for word in title_words):
            total += 180
            matched += 1
            strong_title_match = True
        elif _contains(category_words, variants):
            total += 100
            matched += 1
        elif _contains(ingredient_words, variants):
            total += 45
            matched += 1
        elif any(len(term) >= 4 and word.startswith(term) for word in title_words):
            total += 90
            matched += 1
            strong_title_match = True

    # All words should contribute unless a title match makes an extra everyday word harmless.
    if not matched or (matched < len(query_text.split()) and not strong_title_match):
        return 0
    return total + matched * 10


def prominence_bonus(recipe):
    """A small tie-breaker that can never substitute for a lexical match."""
    maintenance = recipe.get("maintenance") or {}
    return ((MAINTAINED_BONUS if maintenance.get("status") == "maintained" else 0)
            + (OWNER_BONUS if recipe.get("is_owner") else 0))


def rank_recipes(recipes, query, limit=50):
    ranked = []
    for position, recipe in enumerate(recipes):
        score = score_recipe(recipe, query)
        if score:
            ranked.append((score + prominence_bonus(recipe), score, -position, recipe))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in ranked[:limit]]
