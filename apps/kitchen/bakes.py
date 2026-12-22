"""Recipe bake posts and their access policy; rendering is added in later phases."""

import secrets
import sqlite3
import time

from core.media.store import Invalid as MediaInvalid


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_bake_posts (
    id TEXT PRIMARY KEY,
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    author_user_id INTEGER NOT NULL REFERENCES users(id),
    media_id TEXT NOT NULL REFERENCES media_items(id),
    caption TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'private',
    removed_at REAL,
    removed_by_user_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(recipe_kind, recipe_id, media_id)
);
CREATE INDEX IF NOT EXISTS recipe_bake_recipe ON recipe_bake_posts(recipe_kind, recipe_id, created_at);
CREATE TABLE IF NOT EXISTS recipe_bake_headers (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    post_id TEXT NOT NULL REFERENCES recipe_bake_posts(id),
    selected_by_user_id INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(recipe_kind, recipe_id)
);
CREATE TABLE IF NOT EXISTS recipe_related_recipes (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    related_kind TEXT NOT NULL,
    related_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY(recipe_kind, recipe_id, related_kind, related_id)
);
"""

SOURDOUGH_RECIPE_ID = 74605
OLIVE_SOURDOUGH_RECIPE_ID = 74606
SOURDOUGH_MEDIA = (
    ("med-dc71bd45a6c6", "Two sourdough loaves", True),
    ("med-bde38cadd105", "A sourdough loaf", False),
)
REMOVED_SOURDOUGH_MEDIA_ID = "med-80dd7ba73b94"
OLIVE_REPRESENTATIVE_MEDIA_ID = SOURDOUGH_MEDIA[0][0]
OLIVE_REPRESENTATIVE_CAPTION = "Representative sourdough photo"


class BakeError(Exception):
    pass


class BakePosts:
    VISIBILITIES = {"private", "public"}
    DAILY_LIMIT = 20

    def __init__(self, db, cookbooks, media):
        self.db, self.cookbooks, self.media, self._ready = db, cookbooks, media, False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("kitchen_bakes", SCHEMA)
            self._ready = True
        return self.db.connect()

    def _limited(self, user_id, recipe_kind, recipe_id):
        if self.cookbooks.is_owner(recipe_kind, recipe_id, user_id):
            return False
        row = self.db.connect().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if row and row["role"] == "admin":
            return False
        cutoff = time.time() - 86400
        count = self._conn().execute(
            "SELECT COUNT(*) FROM recipe_bake_posts WHERE author_user_id=? AND created_at>=?",
            (user_id, cutoff),
        ).fetchone()[0]
        return count >= self.DAILY_LIMIT

    def ensure_sourdough_setup(self):
        """Idempotently add the approved relation and only currently kept real photos."""
        now = time.time()
        conn = self._conn()
        for recipe_id, related_id in (
            (SOURDOUGH_RECIPE_ID, OLIVE_SOURDOUGH_RECIPE_ID),
            (OLIVE_SOURDOUGH_RECIPE_ID, SOURDOUGH_RECIPE_ID),
        ):
            conn.execute(
                """INSERT OR IGNORE INTO recipe_related_recipes
                   (recipe_kind,recipe_id,related_kind,related_id,created_at) VALUES('meal',?,'meal',?,?)""",
                (recipe_id, related_id, now),
            )
        owner = self.cookbooks.owner("meal", SOURDOUGH_RECIPE_ID)
        if not owner:
            self.db._commit()
            return []
        owner_id = owner["owner_user_id"]
        linked = []
        removed_post_id = f"bake-seed-sourdough-{REMOVED_SOURDOUGH_MEDIA_ID[4:]}"
        conn.execute("DELETE FROM recipe_bake_headers WHERE post_id=?", (removed_post_id,))
        removed = conn.execute("DELETE FROM recipe_bake_posts WHERE id=?", (removed_post_id,)).rowcount
        if removed:
            self.media.release(REMOVED_SOURDOUGH_MEDIA_ID, "recipe_bake", removed_post_id)
        for media_id, _alt_text, header in SOURDOUGH_MEDIA:
            try:
                self.media.kept_picture(media_id, owner_id)
            except MediaInvalid:
                continue
            post_id = f"bake-seed-sourdough-{media_id[4:]}"
            self.media.retain(media_id, "recipe_bake", post_id, owner_id)
            conn.execute(
                """INSERT OR IGNORE INTO recipe_bake_posts
                   (id,recipe_kind,recipe_id,author_user_id,media_id,caption,visibility,created_at,updated_at)
                   VALUES(?,'meal',?,?,?,?, 'public',?,?)""",
                (post_id, SOURDOUGH_RECIPE_ID, owner_id, media_id, "", now, now),
            )
            # Seed labels describe the image for screen readers; they are not contributor captions.
            conn.execute("UPDATE recipe_bake_posts SET caption='' WHERE id=?", (post_id,))
            linked.append(media_id)
            if header:
                conn.execute(
                    """INSERT OR IGNORE INTO recipe_bake_headers
                       (recipe_kind,recipe_id,post_id,selected_by_user_id,updated_at)
                       VALUES('meal',?,?,?,?)""",
                    (SOURDOUGH_RECIPE_ID, post_id, owner_id, now),
                )
        if OLIVE_REPRESENTATIVE_MEDIA_ID in linked:
            post_id = f"bake-seed-olive-{OLIVE_REPRESENTATIVE_MEDIA_ID[4:]}"
            self.media.retain(OLIVE_REPRESENTATIVE_MEDIA_ID, "recipe_bake", post_id, owner_id)
            conn.execute(
                """INSERT OR IGNORE INTO recipe_bake_posts
                   (id,recipe_kind,recipe_id,author_user_id,media_id,caption,visibility,created_at,updated_at)
                   VALUES(?,'meal',?,?,?,?, 'public',?,?)""",
                (post_id, OLIVE_SOURDOUGH_RECIPE_ID, owner_id, OLIVE_REPRESENTATIVE_MEDIA_ID,
                 OLIVE_REPRESENTATIVE_CAPTION, now, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO recipe_bake_headers
                   (recipe_kind,recipe_id,post_id,selected_by_user_id,updated_at)
                   VALUES('meal',?,?,?,?)""",
                (OLIVE_SOURDOUGH_RECIPE_ID, post_id, owner_id, now),
            )
        self.db._commit()
        return linked

    def related_for_user(self, recipe_kind, recipe_id, user_id):
        rows = self._conn().execute(
            """SELECT r.related_kind, r.related_id,
                      COALESCE(NULLIF(m.edited_title,''),m.title) AS title
               FROM recipe_related_recipes r JOIN recipe_complete_meals m ON m.id=r.related_id
               WHERE r.recipe_kind=? AND r.recipe_id=?""",
            (recipe_kind, recipe_id),
        ).fetchall()
        return [{"title": row["title"], "url": f"/apps/recipes/meals/{row['related_id']}"}
                for row in rows if self.cookbooks.can_view(row["related_kind"], row["related_id"], user_id)]

    def related_for_public(self, recipe_kind, recipe_id, shares):
        try:
            # Anonymous reads never initialize schema or commit.
            rows = self.db.connect().execute(
                """SELECT related_id FROM recipe_related_recipes
                   WHERE recipe_kind=? AND recipe_id=? AND related_kind='meal'""",
                (recipe_kind, recipe_id),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return []
        result = []
        for row in rows:
            related = shares.active_recipe(row["related_id"])
            if related:
                recipe, token = related
                result.append({"title": recipe.title, "url": f"/recipes/shared/{token}"})
        return result

    @staticmethod
    def _caption(value):
        return " ".join(str(value or "").split())[:500]

    def _row(self, post_id):
        return self._conn().execute("SELECT * FROM recipe_bake_posts WHERE id=?", [str(post_id or "")]).fetchone()

    @staticmethod
    def _out(row):
        value = dict(row)
        value["image_url"] = f"/kitchen/bakes/{value['id']}/image"
        value["removed"] = value["removed_at"] is not None
        return value

    def create(self, recipe_kind, recipe_id, media_id, author_user_id, caption="", visibility="private"):
        if visibility not in self.VISIBILITIES:
            raise BakeError("Choose private or public visibility.")
        if not self.cookbooks.can_view(recipe_kind, recipe_id, author_user_id):
            raise BakeError("You cannot post to that recipe.")
        if self._limited(author_user_id, recipe_kind, recipe_id):
            raise BakeError("You've reached today's bake post limit. Try again tomorrow.")
        post_id = f"bake-{secrets.token_urlsafe(12)}"
        try:
            self.media.retain(media_id, "recipe_bake", post_id, author_user_id)
        except MediaInvalid as exc:
            raise BakeError(str(exc)) from exc
        now = time.time()
        try:
            self._conn().execute(
                """INSERT INTO recipe_bake_posts
                   (id,recipe_kind,recipe_id,author_user_id,media_id,caption,visibility,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                [post_id, recipe_kind, recipe_id, author_user_id, media_id, self._caption(caption), visibility, now, now],
            )
            self.db._commit()
        except Exception as exc:
            self.media.release(media_id, "recipe_bake", post_id)
            if "UNIQUE constraint" in str(exc):
                row = self._conn().execute(
                    "SELECT * FROM recipe_bake_posts WHERE recipe_kind=? AND recipe_id=? AND media_id=?",
                    [recipe_kind, recipe_id, media_id],
                ).fetchone()
                return self._out(row)
            raise
        return self._out(self._row(post_id))

    def list_for_user(self, recipe_kind, recipe_id, user_id):
        if not self.cookbooks.can_view(recipe_kind, recipe_id, user_id):
            raise BakeError("You cannot view that recipe.")
        rows = self._conn().execute(
            "SELECT * FROM recipe_bake_posts WHERE recipe_kind=? AND recipe_id=? AND removed_at IS NULL ORDER BY created_at",
            [recipe_kind, recipe_id],
        ).fetchall()
        owner = self.cookbooks.is_owner(recipe_kind, recipe_id, user_id)
        return [self._out(row) for row in rows if row["visibility"] == "public" or owner or row["author_user_id"] == user_id]

    def gallery_for_user(self, recipe_kind, recipe_id, user_id):
        """Visible posts plus only the controls the current cook is allowed to use."""
        posts = self.list_for_user(recipe_kind, recipe_id, user_id)
        owner = self.cookbooks.is_owner(recipe_kind, recipe_id, user_id)
        header = self._conn().execute(
            "SELECT post_id FROM recipe_bake_headers WHERE recipe_kind=? AND recipe_id=?",
            [recipe_kind, recipe_id],
        ).fetchone()
        selected = header["post_id"] if header else None
        return [dict(
            post,
            is_author=post["author_user_id"] == user_id,
            can_moderate=owner and post["author_user_id"] != user_id,
            can_select_header=owner,
            is_header=post["id"] == selected,
        ) for post in posts]

    def header_for_user(self, recipe_kind, recipe_id, user_id):
        """The selected post only when it is still visible to this signed-in cook."""
        return next((post for post in self.gallery_for_user(recipe_kind, recipe_id, user_id) if post["is_header"]), None)

    def list_public(self, recipe_kind, recipe_id, public_share_active):
        if not public_share_active:
            return []
        try:
            # Anonymous reads never initialize schema or commit. Publication/posting creates it.
            rows = self.db.connect().execute(
                """SELECT p.*, m.title AS image_alt FROM recipe_bake_posts p JOIN media_items m ON m.id=p.media_id
                   WHERE p.recipe_kind=? AND p.recipe_id=? AND p.visibility='public'
                     AND p.removed_at IS NULL AND m.status='kept' ORDER BY p.created_at""",
                [recipe_kind, recipe_id],
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return []
        return [self._out(row) for row in rows]

    def public_gallery(self, recipe_kind, recipe_id, token):
        """Public posts with token-scoped image URLs and an eligible selected header."""
        posts = self.list_public(recipe_kind, recipe_id, bool(token))
        try:
            selected = self.db.connect().execute(
                "SELECT post_id FROM recipe_bake_headers WHERE recipe_kind=? AND recipe_id=?",
                [recipe_kind, recipe_id],
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            selected = None
        selected_id = selected["post_id"] if selected else None
        return [dict(
            post,
            image_url=f"/recipes/shared/{token}/bakes/{post['id']}/image",
            is_header=post["id"] == selected_id,
        ) for post in posts]

    def edit(self, post_id, user_id, caption, visibility):
        row = self._row(post_id)
        if not row or row["author_user_id"] != user_id or row["removed_at"] is not None:
            raise BakeError("Only the author can edit this bake post.")
        if visibility not in self.VISIBILITIES:
            raise BakeError("Choose private or public visibility.")
        self._conn().execute(
            "UPDATE recipe_bake_posts SET caption=?,visibility=?,updated_at=? WHERE id=?",
            [self._caption(caption), visibility, time.time(), post_id],
        )
        self.db._commit()
        return self._out(self._row(post_id))

    def delete(self, post_id, user_id):
        row = self._row(post_id)
        if not row or row["author_user_id"] != user_id:
            raise BakeError("Only the author can delete this bake post.")
        self._conn().execute("DELETE FROM recipe_bake_headers WHERE post_id=?", [post_id])
        self._conn().execute("DELETE FROM recipe_bake_posts WHERE id=?", [post_id])
        self.db._commit()
        self.media.release(row["media_id"], "recipe_bake", post_id)

    def moderate(self, post_id, owner_user_id):
        row = self._row(post_id)
        if not row or not self.cookbooks.is_owner(row["recipe_kind"], row["recipe_id"], owner_user_id):
            raise BakeError("Only the recipe owner can remove that post.")
        now = time.time()
        self._conn().execute(
            "UPDATE recipe_bake_posts SET removed_at=?,removed_by_user_id=?,updated_at=? WHERE id=?",
            [now, owner_user_id, now, post_id],
        )
        self._conn().execute("DELETE FROM recipe_bake_headers WHERE post_id=?", [post_id])
        self.db._commit()
        self.media.release(row["media_id"], "recipe_bake", post_id)

    def select_header(self, post_id, owner_user_id):
        row = self._row(post_id)
        if not row or row["removed_at"] is not None or not self.cookbooks.is_owner(
            row["recipe_kind"], row["recipe_id"], owner_user_id
        ):
            raise BakeError("Only the recipe owner can select an available post.")
        self._conn().execute(
            """INSERT INTO recipe_bake_headers(recipe_kind,recipe_id,post_id,selected_by_user_id,updated_at)
               VALUES(?,?,?,?,?) ON CONFLICT(recipe_kind,recipe_id) DO UPDATE SET
               post_id=excluded.post_id,selected_by_user_id=excluded.selected_by_user_id,updated_at=excluded.updated_at""",
            [row["recipe_kind"], row["recipe_id"], post_id, owner_user_id, time.time()],
        )
        self.db._commit()

    def image(self, post_id, user_id=None, public_share_active=False):
        row = self._row(post_id)
        if not row or row["removed_at"] is not None:
            raise BakeError("That bake image is unavailable.")
        can_view_recipe = user_id is not None and self.cookbooks.can_view(
            row["recipe_kind"], row["recipe_id"], user_id
        )
        private_ok = can_view_recipe and (
            row["visibility"] == "public"
            or row["author_user_id"] == user_id
            or self.cookbooks.is_owner(row["recipe_kind"], row["recipe_id"], user_id)
        )
        public_ok = public_share_active and row["visibility"] == "public"
        if not (private_ok or public_ok):
            raise BakeError("That bake image is unavailable.")
        try:
            return self.media.sanitized(row["media_id"])
        except MediaInvalid as exc:
            raise BakeError("That bake image is unavailable.") from exc

    def public_image(self, post_id, recipe_kind, recipe_id):
        """Read-only anonymous image authorization scoped to the resolved public recipe."""
        try:
            row = self.db.connect().execute(
                """SELECT p.* FROM recipe_bake_posts p JOIN media_items m ON m.id=p.media_id
                   WHERE p.id=? AND p.recipe_kind=? AND p.recipe_id=? AND p.visibility='public'
                     AND p.removed_at IS NULL AND m.status='kept'""",
                [post_id, recipe_kind, recipe_id],
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            row = None
        if not row:
            raise BakeError("That bake image is unavailable.")
        try:
            return self.media.sanitized(row["media_id"])
        except MediaInvalid as exc:
            raise BakeError("That bake image is unavailable.") from exc
