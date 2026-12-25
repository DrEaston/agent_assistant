"""Versioned privacy and beta-terms consent for invited Kitchen testers."""

from datetime import datetime, timezone

from apps.kitchen.cookbooks import CookbookStore
from database import reset_current_user_id, set_current_user_id


PRIVACY_VERSION = "2026-12-20"
TERMS_VERSION = "2026-12-20-beta-v2"

STARTER_RECIPES = (
    (
        "Blistered Tomato & Basil Pasta",
        "\n".join((
            "Cherry tomatoes (1 pint | 2 pints)",
            "Rigatoni or penne (8 oz | 16 oz)",
            "Garlic cloves, smashed (3 cloves | 6 cloves)",
            "Fresh basil leaves (1 handful | 2 handfuls)",
            "Parmesan cheese, grated (1/3 cup | 2/3 cup)",
            "Olive oil",
            "Kosher salt",
            "Black pepper",
            "Red pepper flakes",
        )),
        "\n".join((
            "Prep time: 10 min · Cook time: 20 min",
            "1. Bring a large pot of salted water to a boil and cook the pasta until al dente, saving 1/2 cup of pasta water.",
            "2. Heat a generous glug of olive oil in a skillet over medium-high heat. Add cherry tomatoes and a pinch of salt; cook 6-8 minutes until skins blister and burst.",
            "3. Lower heat to medium, stir in smashed garlic and a pinch of red pepper flakes, and cook 1 minute until fragrant.",
            "4. Toss in the cooked pasta, a splash of pasta water, torn fresh basil, and grated Parmesan. Taste and adjust salt and pepper.",
        )),
    ),
    (
        "Sheet-Pan Lemon Garlic Chicken & Broccoli",
        "\n".join((
            "Boneless skinless chicken thighs (1 lb | 2 lb)",
            "Broccoli florets (4 cups | 8 cups)",
            "Baby potatoes, halved (12 oz | 24 oz)",
            "Lemon (1 lemon | 2 lemons)",
            "Garlic cloves, minced (3 cloves | 6 cloves)",
            "Olive oil",
            "Dried oregano",
            "Kosher salt",
            "Black pepper",
        )),
        "\n".join((
            "Prep time: 10 min · Cook time: 25 min",
            "1. Heat the oven to 425°F and line a large sheet pan with parchment.",
            "2. Toss halved baby potatoes with olive oil, salt, and pepper, then roast for 10 minutes to get a head start.",
            "3. Toss chicken thighs and broccoli with olive oil, minced garlic, lemon zest, dried oregano, salt, and pepper.",
            "4. Push potatoes to one side, spread chicken and broccoli in a single layer, and roast 15-18 minutes until chicken reaches 165°F and broccoli edges crisp. Squeeze fresh lemon juice over the pan before serving.",
        )),
    ),
)


def seed_starter_recipes(db, user_id):
    """Create 2 private starter recipes for a cook if they don't already have them."""
    if not user_id:
        return []
    conn = db.connect()
    existing_titles = {
        (row[0] or "").strip().lower()
        for row in conn.execute(
            "SELECT title FROM recipe_complete_meals WHERE user_id = ?", (user_id,)
        ).fetchall()
    }
    token = set_current_user_id(user_id)
    created_ids = []
    try:
        for title, ingredients_text, instructions_text in STARTER_RECIPES:
            if title.strip().lower() in existing_titles:
                continue
            meal_id = db.create_saved_recipe_meal(
                title, ingredients_text, instructions_text, visibility="private"
            )
            created_ids.append(meal_id)
        if created_ids:
            CookbookStore(db).sync()
    finally:
        reset_current_user_id(token)
    return created_ids

SCHEMA = """CREATE TABLE IF NOT EXISTS kitchen_tester_consent (
    user_id INTEGER PRIMARY KEY,
    invited_at TEXT NOT NULL,
    privacy_version TEXT NOT NULL DEFAULT '',
    privacy_accepted_at TEXT,
    terms_version TEXT NOT NULL DEFAULT '',
    terms_accepted_at TEXT
)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Consent:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(SCHEMA)
        return conn

    def get(self, user_id):
        row = self._conn().execute(
            "SELECT * FROM kitchen_tester_consent WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def ensure_invited(self, user_id):
        self._conn().execute(
            "INSERT OR IGNORE INTO kitchen_tester_consent (user_id, invited_at) VALUES (?, ?)",
            (user_id, _now()),
        )
        self.db._commit()
        return self.get(user_id)

    def accepted_current(self, user_id):
        record = self.get(user_id)
        return bool(
            record
            and record["privacy_version"] == PRIVACY_VERSION
            and record["privacy_accepted_at"]
            and record["terms_version"] == TERMS_VERSION
            and record["terms_accepted_at"]
        )

    def accept(self, user_id, privacy_accepted, terms_accepted):
        if not privacy_accepted or not terms_accepted:
            raise ValueError("Accept both the privacy notice and beta terms to continue.")
        self.ensure_invited(user_id)
        accepted_at = _now()
        self._conn().execute(
            "UPDATE kitchen_tester_consent SET privacy_version=?, privacy_accepted_at=?, "
            "terms_version=?, terms_accepted_at=? WHERE user_id=?",
            (PRIVACY_VERSION, accepted_at, TERMS_VERSION, accepted_at, user_id),
        )
        self.db._commit()
        return self.get(user_id)
