"""Public recipe share policy and the allowlisted snapshot used by every output."""

from dataclasses import asdict, dataclass
import hashlib
import json
import re
import secrets
import sqlite3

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
