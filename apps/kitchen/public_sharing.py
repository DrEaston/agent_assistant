"""Public recipe share policy and the allowlisted snapshot used by every output."""

from dataclasses import asdict, dataclass
import base64
import hashlib
import io
import json
import re
import secrets
import sqlite3
import textwrap
import os

import fitz
from cryptography.fernet import Fernet, InvalidToken

from database import get_current_user_id

from .cookbooks import CookbookStore
from .recipe_content import parse_instructions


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
CREATE TABLE IF NOT EXISTS recipe_public_share_preferences (
    owner_user_id INTEGER PRIMARY KEY REFERENCES users(id),
    cookbook_default TEXT NOT NULL DEFAULT 'private'
        CHECK (cookbook_default IN ('private', 'unlisted')),
    disclosure_version INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS recipe_public_share_overrides (
    recipe_id INTEGER PRIMARY KEY,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    sharing_choice TEXT NOT NULL
        CHECK (sharing_choice IN ('default', 'private', 'unlisted')),
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

TOKEN_PURPOSE = b"dieter:kitchen:public-recipe-token:v1\0"

STAT = re.compile(
    r"\b(prep|cook(?:ing)?)\s*(?:time)?\s*[:-]\s*"
    r"(\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:min(?:ute)?s?|hours?|hrs?))\b",
    re.I,
)
YIELD = re.compile(r"\b(?:serves|servings?|yield|makes)\s*:?\s*(\d+(?:\s*-\s*\d+)?)\b", re.I)
MAX_ATTRIBUTION = 200
SHARING_DISCLOSURE_VERSION = 1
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
    source_attribution: str = ""
    source_url: str = ""

    @classmethod
    def from_json(cls, value):
        data = json.loads(value)
        return cls(**{name: str(data.get(name) or "") for name in cls.__dataclass_fields__})


@dataclass(frozen=True)
class OwnerShareState:
    """Owner-only policy result. The token is present only when it can be recovered safely."""

    eligible: bool
    enabled_by_policy: bool
    has_share: bool
    active: bool
    legacy: bool
    token: str | None
    cookbook_default: str
    recipe_choice: str
    disclosure_version: int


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
        write_line(f"Shared by {recipe.attribution}", size=10, gap=3 if recipe.source_attribution else 5)
    if recipe.source_attribution:
        credit_line = f"Source: {recipe.source_attribution}"
        if recipe.source_url:
            credit_line += f" ({recipe.source_url})"
        write_line(credit_line, size=10, gap=5)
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
    parsed = parse_instructions(recipe.instructions)
    if parsed.tips:
        write_line(parsed.tip_title, size=13, bold=True, gap=3)
        for tip in parsed.tips:
            write_line(f"- {tip}", indent=8)
        y += 10
    write_line("Steps", size=15, bold=True, gap=3)
    for number, line in enumerate(parsed.steps, 1):
        write_line(f"{number}. {line}", indent=8, gap=2)

    output = io.BytesIO()
    document.save(output, garbage=4, deflate=True)
    document.close()
    return output.getvalue()


class PublicRecipeShares:
    """Owner-only publication and bearer-token lookup for recipe snapshots."""

    def __init__(self, db, secret_key=None):
        self.db = db
        self.secret_key = (
            secret_key if secret_key is not None else (os.getenv("SECRET_KEY") or "dieter-local-secret")
        )
        self._ready = False

    @staticmethod
    def _stored_visibility(choice):
        """Keep existing unlisted rows/links while presenting the simpler Public label."""
        return "unlisted" if choice == "public" else choice

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(recipe_public_shares)")}
            if "encrypted_token" not in columns:
                conn.execute("ALTER TABLE recipe_public_shares ADD COLUMN encrypted_token TEXT")
            if "snapshot_updated_at" not in columns:
                conn.execute("ALTER TABLE recipe_public_shares ADD COLUMN snapshot_updated_at TEXT")
            self.db._commit()
            self._ready = True
        return conn

    def ensure_schema(self):
        """Apply additive share-table upgrades from an authenticated write-capable path."""
        self._conn()

    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(str(token).encode("utf-8")).hexdigest()

    def _fernet(self):
        if not self.secret_key:
            return None
        material = TOKEN_PURPOSE + str(self.secret_key).encode("utf-8")
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(material).digest()))

    def _encrypt_token(self, token):
        fernet = self._fernet()
        if fernet is None:
            return None
        return fernet.encrypt(token.encode("utf-8")).decode("ascii")

    def _decrypt_token(self, encrypted_token):
        fernet = self._fernet()
        if fernet is None or not encrypted_token:
            return None
        try:
            token = fernet.decrypt(encrypted_token.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError):
            return None
        return token

    def source_url(self, recipe_id):
        """Return an active public source URL without exposing stored token material."""
        try:
            row = self.db.connect().execute(
                """SELECT token_hash, encrypted_token FROM recipe_public_shares
                   WHERE recipe_id = ? AND revoked_at IS NULL""", (recipe_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        if not row:
            return None
        token = self._decrypt_token(row["encrypted_token"])
        if not token or not secrets.compare_digest(self._token_hash(token), row["token_hash"]):
            return None
        return f"/recipes/shared/{token}"

    def shared_forks(self, recipe_id):
        """List only direct forks whose owners explicitly keep a working public link."""
        try:
            rows = self.db.connect().execute(
                """SELECT s.snapshot_json, s.token_hash, s.encrypted_token
                   FROM recipe_cookbook_entries e
                   JOIN recipe_public_shares s ON s.recipe_id = e.recipe_id
                   WHERE e.parent_kind = 'meal' AND e.parent_id = ? AND s.revoked_at IS NULL
                   ORDER BY s.created_at""", (recipe_id,),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower() and "no such column" not in str(exc).lower():
                raise
            return []
        result = []
        for row in rows:
            token = self._decrypt_token(row["encrypted_token"])
            if not token or not secrets.compare_digest(self._token_hash(token), row["token_hash"]):
                continue
            snapshot = SharedRecipe.from_json(row["snapshot_json"])
            result.append({
                "title": snapshot.title,
                "creator": snapshot.attribution or "Another cook",
                "url": f"/recipes/shared/{token}",
            })
        return result

    def set_cookbook_preference(self, choice, disclosure_version, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        choice = self._stored_visibility(choice)
        if user_id is None or choice not in {"private", "unlisted"} or int(disclosure_version) < 1:
            return False
        self._conn().execute(
            """INSERT INTO recipe_public_share_preferences
                   (owner_user_id, cookbook_default, disclosure_version, updated_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(owner_user_id) DO UPDATE SET
                 cookbook_default = excluded.cookbook_default,
                 disclosure_version = excluded.disclosure_version,
                 updated_at = CURRENT_TIMESTAMP""",
            (user_id, choice, int(disclosure_version)),
        )
        self.db._commit()
        return True

    def choose_cookbook_default(self, choice, user_id=None):
        """Record the disclosed choice without ever publishing recipes in bulk."""
        user_id = get_current_user_id() if user_id is None else user_id
        choice = self._stored_visibility(choice)
        if not self.set_cookbook_preference(choice, SHARING_DISCLOSURE_VERSION, user_id):
            return False
        if choice == "private":
            # Turning the default off disables links created under that default. Explicit
            # per-recipe shares and unrecoverable legacy #309 links remain untouched.
            self._conn().execute(
                """UPDATE recipe_public_shares SET revoked_at = CURRENT_TIMESTAMP
                   WHERE owner_user_id = ? AND encrypted_token IS NOT NULL
                     AND recipe_id NOT IN (
                       SELECT recipe_id FROM recipe_public_share_overrides
                       WHERE owner_user_id = ? AND sharing_choice = 'unlisted'
                     )""",
                (user_id, user_id),
            )
            self.db._commit()
        return True

    def choose_recipe_sharing(self, recipe_id, choice, attribution="", user_id=None):
        """Apply an owner override and reconcile this recipe's existing link."""
        user_id = get_current_user_id() if user_id is None else user_id
        choice = self._stored_visibility(choice)
        if not self.set_recipe_override(recipe_id, choice, user_id):
            return False
        state = self.owner_state(recipe_id, user_id)
        if state is None:
            return False
        if state.enabled_by_policy:
            return self.enable(recipe_id, attribution, user_id) is not None
        if state.has_share and state.active:
            self.revoke(recipe_id, user_id)
        return True

    def set_recipe_override(self, recipe_id, choice, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        choice = self._stored_visibility(choice)
        if choice not in {"default", "private", "unlisted"}:
            return False
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return False
        self._conn().execute(
            """INSERT INTO recipe_public_share_overrides
                   (recipe_id, owner_user_id, sharing_choice, updated_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(recipe_id) DO UPDATE SET
                 owner_user_id = excluded.owner_user_id,
                 sharing_choice = excluded.sharing_choice,
                 updated_at = CURRENT_TIMESTAMP""",
            (recipe_id, user_id, choice),
        )
        self.db._commit()
        return True

    def _choices(self, recipe_id, user_id):
        preference = self._conn().execute(
            """SELECT cookbook_default, disclosure_version
               FROM recipe_public_share_preferences WHERE owner_user_id = ?""", (user_id,),
        ).fetchone()
        override = self._conn().execute(
            """SELECT sharing_choice FROM recipe_public_share_overrides
               WHERE recipe_id = ? AND owner_user_id = ?""", (recipe_id, user_id),
        ).fetchone()
        cookbook_default = (
            preference["cookbook_default"]
            if preference and preference["disclosure_version"] > 0 else "private"
        )
        recipe_choice = override["sharing_choice"] if override else "default"
        enabled = recipe_choice == "unlisted" or (
            recipe_choice == "default" and cookbook_default == "unlisted"
        )
        disclosure_version = int(preference["disclosure_version"]) if preference else 0
        return cookbook_default, recipe_choice, enabled, disclosure_version

    def preview(self, recipe_id, attribution="", user_id=None):
        """Build an unsaved preview, but only for the recipe's authenticated owner."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return None
        row = self._conn().execute(
            """SELECT COALESCE(NULLIF(edited_title, ''), title) AS title,
                      COALESCE(NULLIF(edited_ingredients_text, ''), ingredients_text) AS ingredients,
                      COALESCE(NULLIF(edited_instructions_text, ''), instructions_text) AS instructions,
                      COALESCE(source_attribution, '') AS source_attribution,
                      COALESCE(source_url, '') AS source_url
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
        if not str(row["ingredients"] or "").strip() or not str(row["instructions"] or "").strip():
            return None
        raw_source_url = str(row["source_url"] or "").strip()
        safe_source_url = (
            raw_source_url if raw_source_url.lower().startswith(("http://", "https://")) and " " not in raw_source_url else ""
        )
        return SharedRecipe(
            title=row["title"], ingredients=row["ingredients"], instructions=row["instructions"],
            yield_text=found_yield.group(1) if found_yield else "",
            prep_time=times.get("prep", ""), cook_time=times.get("cook", ""), attribution=attribution,
            source_attribution=" ".join(str(row["source_attribution"] or "").split())[:160],
            source_url=safe_source_url,
        )

    def publish(self, recipe_id, attribution="", user_id=None):
        """Compatibility action for the existing explicit Replace link control."""
        return self.replace_link(recipe_id, attribution, user_id)

    def _create_or_recover(self, recipe_id, attribution="", user_id=None):
        """Create or recover one stable link without changing its frozen snapshot."""
        user_id = get_current_user_id() if user_id is None else user_id
        snapshot = self.preview(recipe_id, attribution, user_id)
        if snapshot is None:
            return None
        existing = self._conn().execute(
            """SELECT token_hash, encrypted_token FROM recipe_public_shares
               WHERE recipe_id = ? AND owner_user_id = ?""", (recipe_id, user_id),
        ).fetchone()
        if existing:
            token = self._decrypt_token(existing["encrypted_token"])
            if token and secrets.compare_digest(self._token_hash(token), existing["token_hash"]):
                return token
            return None  # Legacy or damaged encrypted material must never rotate implicitly.
        token = secrets.token_urlsafe(32)
        encrypted_token = self._encrypt_token(token)
        if encrypted_token is None:
            return None
        self._conn().execute(
            """INSERT INTO recipe_public_shares
                   (recipe_id, owner_user_id, token_hash, encrypted_token, snapshot_json,
                    snapshot_updated_at, revoked_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, NULL)""",
            (recipe_id, user_id, self._token_hash(token), encrypted_token,
             json.dumps(asdict(snapshot), sort_keys=True)),
        )
        self.db._commit()
        return token

    def update_snapshot(self, recipe_id, attribution="", user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        snapshot = self.preview(recipe_id, attribution, user_id)
        if snapshot is None:
            return False
        cursor = self._conn().execute(
            """UPDATE recipe_public_shares
               SET snapshot_json = ?, snapshot_updated_at = CURRENT_TIMESTAMP
               WHERE recipe_id = ? AND owner_user_id = ? AND encrypted_token IS NOT NULL""",
            (json.dumps(asdict(snapshot), sort_keys=True), recipe_id, user_id),
        )
        self.db._commit()
        return cursor.rowcount == 1

    def enable(self, recipe_id, attribution="", user_id=None):
        """Create lazily when policy permits, or re-enable the recoverable stable link."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return None
        _, _, enabled, _ = self._choices(recipe_id, user_id)
        if not enabled:
            return None
        token = self._create_or_recover(recipe_id, attribution, user_id)
        if token is None:
            return None
        self._conn().execute(
            """UPDATE recipe_public_shares SET revoked_at = NULL
               WHERE recipe_id = ? AND owner_user_id = ?""", (recipe_id, user_id),
        )
        self.db._commit()
        return token

    def replace_link(self, recipe_id, attribution="", user_id=None):
        """Intentionally invalidate any old URL and create a new recoverable token."""
        user_id = get_current_user_id() if user_id is None else user_id
        snapshot = self.preview(recipe_id, attribution, user_id)
        if snapshot is None or self._fernet() is None:
            return None
        token = secrets.token_urlsafe(32)
        encrypted_token = self._encrypt_token(token)
        self._conn().execute(
            """INSERT INTO recipe_public_shares
                   (recipe_id, owner_user_id, token_hash, encrypted_token, snapshot_json,
                    snapshot_updated_at, created_at, revoked_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL)
               ON CONFLICT(recipe_id) DO UPDATE SET
                 owner_user_id = excluded.owner_user_id,
                 token_hash = excluded.token_hash,
                 encrypted_token = excluded.encrypted_token,
                 snapshot_json = excluded.snapshot_json,
                 snapshot_updated_at = CURRENT_TIMESTAMP,
                 created_at = CURRENT_TIMESTAMP,
                 revoked_at = NULL""",
            (recipe_id, user_id, self._token_hash(token), encrypted_token,
             json.dumps(asdict(snapshot), sort_keys=True)),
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

    def owner_state(self, recipe_id, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not CookbookStore(self.db).is_owner("meal", recipe_id, user_id):
            return None
        cookbook_default, recipe_choice, enabled, disclosure_version = self._choices(recipe_id, user_id)
        eligible = self.preview(recipe_id, user_id=user_id) is not None
        row = self._conn().execute(
            """SELECT token_hash, encrypted_token, revoked_at FROM recipe_public_shares
               WHERE recipe_id = ? AND owner_user_id = ?""", (recipe_id, user_id),
        ).fetchone()
        token = self._decrypt_token(row["encrypted_token"]) if row else None
        if row and token and not secrets.compare_digest(self._token_hash(token), row["token_hash"]):
            token = None
        return OwnerShareState(
            eligible=eligible, enabled_by_policy=eligible and enabled, has_share=bool(row),
            active=bool(row and row["revoked_at"] is None),
            legacy=bool(row and token is None), token=token,
            cookbook_default=cookbook_default, recipe_choice=recipe_choice,
            disclosure_version=disclosure_version,
        )

    def lookup(self, token):
        """Resolve only a live bearer token; IDs, guesses, replaced links and revoked links fail alike."""
        resolved = self.resolve(token)
        return resolved[0] if resolved else None

    def resolve(self, token):
        """Resolve a live token to its allowlisted snapshot and internal recipe id."""
        if not isinstance(token, str) or len(token) < 32 or len(token) > 128:
            return None
        try:
            # Anonymous reads never create schema or commit. The owner publication path creates the table.
            row = self.db.connect().execute(
                """SELECT recipe_id, snapshot_json FROM recipe_public_shares
                   WHERE token_hash = ? AND revoked_at IS NULL""",
                (self._token_hash(token),),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        return (SharedRecipe.from_json(row["snapshot_json"]), row["recipe_id"]) if row else None

    def active_recipe(self, recipe_id):
        """Return a public snapshot and recoverable current token, or nothing."""
        try:
            row = self.db.connect().execute(
                """SELECT snapshot_json, encrypted_token, token_hash FROM recipe_public_shares
                   WHERE recipe_id=? AND revoked_at IS NULL""", (recipe_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        if not row:
            return None
        token = self._decrypt_token(row["encrypted_token"])
        if not token or not secrets.compare_digest(self._token_hash(token), row["token_hash"]):
            return None
        return SharedRecipe.from_json(row["snapshot_json"]), token
