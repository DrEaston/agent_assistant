"""Versioned, private-by-default recipe collection import and export."""

import json
import uuid

from database import get_current_user_id


FORMAT = "dieter-kitchen-recipes"
VERSION = 1
MAX_RECIPES = 1000
MAX_TEXT = 100_000


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_portable_ids (
    recipe_id INTEGER PRIMARY KEY,
    portable_id TEXT NOT NULL,
    origin_author TEXT NOT NULL,
    source_author TEXT,
    imported_at TEXT
);
CREATE INDEX IF NOT EXISTS recipe_portable_lookup ON recipe_portable_ids(portable_id);
"""


class PortableRecipeError(ValueError):
    """The supplied collection is unsafe or not in the supported format."""


class PortableRecipes:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.executescript(SCHEMA)
        return conn

    @staticmethod
    def _text(value, field, *, required=False):
        if not isinstance(value, str):
            raise PortableRecipeError(f"{field} must be text.")
        value = value.strip()
        if required and not value:
            raise PortableRecipeError(f"{field} cannot be empty.")
        if len(value) > MAX_TEXT:
            raise PortableRecipeError(f"{field} is too long.")
        return value

    def export_collection(self, recipe_ids=None):
        """Export recipes owned by the active cook; shares and private notes never follow."""
        from .cookbooks import CookbookStore

        user_id = get_current_user_id()
        if user_id is None:
            raise PortableRecipeError("A signed-in cook is required to export recipes.")
        CookbookStore(self.db).sync()
        conn = self._conn()
        owner = conn.execute("SELECT display_name FROM users WHERE id = ?", (user_id,)).fetchone()
        wanted = None if recipe_ids is None else {int(recipe_id) for recipe_id in recipe_ids}
        rows = conn.execute(
            """SELECT id, COALESCE(NULLIF(edited_title, ''), title) AS title,
                      COALESCE(NULLIF(edited_ingredients_text, ''), ingredients_text) AS ingredients,
                      COALESCE(NULLIF(edited_instructions_text, ''), instructions_text) AS instructions
               FROM recipe_complete_meals WHERE user_id = ? ORDER BY id""",
            (user_id,),
        ).fetchall()
        if wanted is not None:
            rows = [row for row in rows if row["id"] in wanted]
            missing = wanted - {row["id"] for row in rows}
            if missing:
                raise PortableRecipeError("Every exported recipe must belong to the signed-in cook.")
        recipes = []
        for row in rows:
            metadata = conn.execute(
                "SELECT portable_id, origin_author, source_author FROM recipe_portable_ids WHERE recipe_id = ?",
                (row["id"],),
            ).fetchone()
            if not metadata:
                lineage = conn.execute(
                    """SELECT u.display_name AS source_author
                       FROM recipe_cookbook_entries child
                       LEFT JOIN recipe_cookbook_entries parent
                         ON parent.recipe_kind = child.parent_kind AND parent.recipe_id = child.parent_id
                       LEFT JOIN users u ON u.id = parent.owner_user_id
                       WHERE child.recipe_kind = 'meal' AND child.recipe_id = ?""",
                    (row["id"],),
                ).fetchone()
                metadata = {
                    "portable_id": str(uuid.uuid4()),
                    "origin_author": owner["display_name"],
                    "source_author": lineage["source_author"] if lineage else None,
                }
                conn.execute(
                    """INSERT INTO recipe_portable_ids
                       (recipe_id, portable_id, origin_author, source_author)
                       VALUES (?, ?, ?, ?)""",
                    (row["id"], metadata["portable_id"], metadata["origin_author"], metadata["source_author"]),
                )
            recipes.append({
                "id": metadata["portable_id"],
                "title": row["title"],
                "ingredients": row["ingredients"],
                "instructions": row["instructions"],
                "attribution": {
                    "author": metadata["origin_author"],
                    "source_author": metadata["source_author"],
                },
            })
        self.db._commit()
        return {"format": FORMAT, "version": VERSION, "recipes": recipes}

    def import_collection(self, payload):
        """Validate a whole collection, then add new owned recipes without overwriting."""
        from .cookbooks import CookbookStore

        user_id = get_current_user_id()
        if user_id is None:
            raise PortableRecipeError("A signed-in cook is required to import recipes.")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise PortableRecipeError("The recipe file is not valid JSON.") from exc
        if not isinstance(payload, dict) or payload.get("format") != FORMAT or payload.get("version") != VERSION:
            raise PortableRecipeError(f"Expected {FORMAT} version {VERSION}.")
        raw_recipes = payload.get("recipes")
        if not isinstance(raw_recipes, list) or len(raw_recipes) > MAX_RECIPES:
            raise PortableRecipeError(f"recipes must be a list of at most {MAX_RECIPES} items.")

        clean = []
        seen = set()
        for index, recipe in enumerate(raw_recipes):
            if not isinstance(recipe, dict):
                raise PortableRecipeError(f"recipes[{index}] must be an object.")
            portable_id = self._text(recipe.get("id"), f"recipes[{index}].id", required=True)
            try:
                uuid.UUID(portable_id)
            except ValueError as exc:
                raise PortableRecipeError(f"recipes[{index}].id must be a UUID.") from exc
            if portable_id in seen:
                raise PortableRecipeError(f"Duplicate recipe id in file: {portable_id}.")
            seen.add(portable_id)
            attribution = recipe.get("attribution")
            if not isinstance(attribution, dict):
                raise PortableRecipeError(f"recipes[{index}].attribution must be an object.")
            clean.append({
                "portable_id": portable_id,
                "title": self._text(recipe.get("title"), f"recipes[{index}].title", required=True),
                "ingredients": self._text(recipe.get("ingredients"), f"recipes[{index}].ingredients"),
                "instructions": self._text(recipe.get("instructions"), f"recipes[{index}].instructions"),
                "author": self._text(attribution.get("author"), f"recipes[{index}].attribution.author", required=True),
                "source_author": self._text(attribution.get("source_author") or "", f"recipes[{index}].attribution.source_author"),
            })

        CookbookStore(self.db).sync()
        conn = self._conn()
        imported, skipped = [], []
        for recipe in clean:
            prior = conn.execute(
                """SELECT p.recipe_id FROM recipe_portable_ids p
                   JOIN recipe_complete_meals r ON r.id = p.recipe_id
                   WHERE p.portable_id = ? AND r.user_id = ?""",
                (recipe["portable_id"], user_id),
            ).fetchone()
            if prior:
                skipped.append({"portable_id": recipe["portable_id"], "recipe_id": prior["recipe_id"],
                                "outcome": "already_imported"})
                continue
            title = self._available_title(conn, user_id, recipe["title"])
            source_group_id = conn.execute(
                "SELECT COALESCE(MIN(source_group_id), 0) - 1 FROM recipe_complete_meals"
            ).fetchone()[0]
            cursor = conn.execute(
                """INSERT INTO recipe_complete_meals
                   (source_group_id, source_kind, title, ingredients_text, instructions_text,
                    status, quality_notes_json, updated_at, user_id, visibility)
                   VALUES (?, 'portable-import', ?, ?, ?, 'ready', '[]', CURRENT_TIMESTAMP, ?, 'private')""",
                (source_group_id, title, recipe["ingredients"], recipe["instructions"], user_id),
            )
            recipe_id = cursor.lastrowid
            conn.execute(
                """INSERT INTO recipe_cookbook_entries
                   (recipe_kind, recipe_id, owner_user_id) VALUES ('meal', ?, ?)""",
                (recipe_id, user_id),
            )
            conn.execute(
                """INSERT INTO recipe_portable_ids
                   (recipe_id, portable_id, origin_author, source_author, imported_at)
                   VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                (recipe_id, recipe["portable_id"], recipe["author"], recipe["source_author"] or None),
            )
            imported.append({"portable_id": recipe["portable_id"], "recipe_id": recipe_id,
                             "title": title, "outcome": "imported"})
        self.db._commit()
        return {"imported": imported, "skipped": skipped}

    @staticmethod
    def _available_title(conn, user_id, title):
        existing = {row["title"].casefold() for row in conn.execute(
            """SELECT COALESCE(NULLIF(edited_title, ''), title) AS title
               FROM recipe_complete_meals WHERE user_id = ?""", (user_id,)
        ).fetchall()}
        if title.casefold() not in existing:
            return title
        base = f"{title} (imported)"
        candidate, number = base, 2
        while candidate.casefold() in existing:
            candidate = f"{base} {number}"
            number += 1
        return candidate

    def attribution(self, recipe_id):
        """Return portable attribution for a recipe owned by the active cook."""
        row = self._conn().execute(
            """SELECT p.origin_author AS author, p.source_author
               FROM recipe_portable_ids p JOIN recipe_complete_meals r ON r.id = p.recipe_id
               WHERE p.recipe_id = ? AND r.user_id = ?""",
            (recipe_id, get_current_user_id()),
        ).fetchone()
        return dict(row) if row else None
