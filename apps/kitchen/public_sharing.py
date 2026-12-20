"""Public recipe share policy and the allowlisted snapshot used by every output."""

from dataclasses import asdict, dataclass
import hashlib
import io
import json
import re
import secrets
import sqlite3
import textwrap

import fitz

from database import get_current_user_id

from .cookbooks import CookbookStore


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_public_shares (
    recipe_id INTEGER PRIMARY KEY,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE,
    snapshot_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS recipe_public_share_token
    ON recipe_public_shares(token_hash, revoked_at);
"""

STAT = re.compile(
    r"\b(prep|cook(?:ing)?)\s*(?:time)?\s*[:-]\s*"
    r"(\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?))\b",
    re.I,
)
YIELD = re.compile(r"\b(?:serves|servings?|yield|makes)\s*:?\s*(\d+(?:\s*-\s*\d+)?)\b", re.I)
MAX_ATTRIBUTION = 200
PDF_MARGIN = 54
PDF_LINE_HEIGHT = 14


@dataclass(frozen=True)
class SharedRecipe:
    """The complete and immutable public contract; no database row leaks through."""

    title: str
    ingredients: str
    instructions: str
    yield_text: str
    prep_time: str
    cook_time: str
    attribution: str

    @classmethod
    def from_json(cls, value):
        data = json.loads(value)
        return cls(**{name: str(data.get(name) or "") for name in cls.__dataclass_fields__})


def shared_recipe_pdf(recipe):
    """Build a print-ready PDF using only the public SharedRecipe contract."""
    document = fitz.open()
    page = None
    y = 0

    def new_page():
        nonlocal page, y
        page = document.new_page(width=612, height=792)
        y = PDF_MARGIN
        page.insert_text((PDF_MARGIN, 30), "Deeter Kitchen - shared recipe", fontsize=8, color=(0.35, 0.35, 0.35))

    def write_line(value, *, size=11, bold=False, indent=0, gap=0):
        nonlocal y
        value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))
        width = max(24, int((504 - indent) / (size * 0.52)))
        lines = textwrap.wrap(value, width=width, replace_whitespace=False, drop_whitespace=True) or [""]
        for line in lines:
            if y + PDF_LINE_HEIGHT > 738:
                new_page()
            page.insert_text(
                (PDF_MARGIN + indent, y), line, fontsize=size,
                fontname="hebo" if bold else "helv", color=(0.08, 0.08, 0.08),
            )
            y += max(PDF_LINE_HEIGHT, size + 3)
        y += gap

    new_page()
    write_line(recipe.title, size=20, bold=True, gap=5)
    if recipe.attribution:
        write_line(f"Shared by {recipe.attribution}", size=10, gap=5)
    stats = []
    if recipe.yield_text:
        stats.append(f"Yield: {recipe.yield_text}")
    if recipe.prep_time:
        stats.append(f"Prep: {recipe.prep_time}")
    if recipe.cook_time:
        stats.append(f"Cook: {recipe.cook_time}")
    if stats:
        write_line("   |   ".join(stats), size=10, gap=12)
    write_line("Ingredients", size=15, bold=True, gap=3)
    for line in recipe.ingredients.splitlines():
        if line.strip():
            write_line(f"- {line.strip()}", indent=8)
    y += 10
    write_line("Steps", size=15, bold=True, gap=3)
    for number, line in enumerate((line.strip() for line in recipe.instructions.splitlines() if line.strip()), 1):
        write_line(f"{number}. {line}", indent=8, gap=2)

    output = io.BytesIO()
    document.save(output, garbage=4, deflate=True)
    document.close()
    return output.getvalue()


class PublicRecipeShares:
    """Owner-only publication and bearer-token lookup for recipe snapshots."""

    def __init__(self, db):
        self.db = db
        self._ready = False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(str(token).encode("utf-8")).hexdigest()

    def preview(self, recipe_id, attribution="", user_id=None):
        """Build an unsaved preview, but only for the recipe's authenticated owner."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return None
        row = self._conn().execute(
            """SELECT COALESCE(NULLIF(edited_title, ''), title) AS title,
                      COALESCE(NULLIF(edited_ingredients_text, ''), ingredients_text) AS ingredients,
                      COALESCE(NULLIF(edited_instructions_text, ''), instructions_text) AS instructions
               FROM recipe_complete_meals WHERE id = ? AND user_id = ?""",
            (recipe_id, user_id),
        ).fetchone()
        if not row:
            return None
        attribution = str(attribution or "").strip()
        if len(attribution) > MAX_ATTRIBUTION:
            raise ValueError("Attribution must be 200 characters or fewer.")
        text = "\n".join((row["ingredients"], row["instructions"]))
        times = {}
        for match in STAT.finditer(text):
            times.setdefault("cook" if match.group(1).lower().startswith("cook") else "prep", match.group(2).strip())
        found_yield = YIELD.search(text)
        return SharedRecipe(
            title=row["title"], ingredients=row["ingredients"], instructions=row["instructions"],
            yield_text=found_yield.group(1) if found_yield else "",
            prep_time=times.get("prep", ""), cook_time=times.get("cook", ""), attribution=attribution,
        )

    def publish(self, recipe_id, attribution="", user_id=None):
        """Publish or replace a link, returning its bearer token exactly once."""
        user_id = get_current_user_id() if user_id is None else user_id
        snapshot = self.preview(recipe_id, attribution, user_id)
        if snapshot is None:
            return None
        token = secrets.token_urlsafe(32)
        self._conn().execute(
            """INSERT INTO recipe_public_shares
                   (recipe_id, owner_user_id, token_hash, snapshot_json, revoked_at)
               VALUES (?, ?, ?, ?, NULL)
               ON CONFLICT(recipe_id) DO UPDATE SET
                   owner_user_id = excluded.owner_user_id,
                   token_hash = excluded.token_hash,
                   snapshot_json = excluded.snapshot_json,
                   created_at = CURRENT_TIMESTAMP,
                   revoked_at = NULL""",
            (recipe_id, user_id, self._token_hash(token), json.dumps(asdict(snapshot), sort_keys=True)),
        )
        self.db._commit()
        return token

    def revoke(self, recipe_id, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return False
        cursor = self._conn().execute(
            """UPDATE recipe_public_shares SET revoked_at = CURRENT_TIMESTAMP
               WHERE recipe_id = ? AND owner_user_id = ? AND revoked_at IS NULL""",
            (recipe_id, user_id),
        )
        self.db._commit()
        return cursor.rowcount == 1

    def active_snapshot(self, recipe_id, user_id=None):
        """Return the owner's current published snapshot without exposing its token hash."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return None
        row = self._conn().execute(
            """SELECT snapshot_json FROM recipe_public_shares
               WHERE recipe_id = ? AND owner_user_id = ? AND revoked_at IS NULL""",
            (recipe_id, user_id),
        ).fetchone()
        return SharedRecipe.from_json(row["snapshot_json"]) if row else None

    def lookup(self, token):
        """Resolve only a live bearer token; IDs, guesses, replaced links and revoked links fail alike."""
        if not isinstance(token, str) or len(token) < 32 or len(token) > 128:
            return None
        try:
            # Anonymous reads never create schema or commit. The owner publication path creates the table.
            row = self.db.connect().execute(
                """SELECT snapshot_json FROM recipe_public_shares
                   WHERE token_hash = ? AND revoked_at IS NULL""",
                (self._token_hash(token),),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        return SharedRecipe.from_json(row["snapshot_json"]) if row else None
