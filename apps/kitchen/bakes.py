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
"""


class BakeError(Exception):
    pass


class BakePosts:
    VISIBILITIES = {"private", "public"}

    def __init__(self, db, cookbooks, media):
        self.db, self.cookbooks, self.media, self._ready = db, cookbooks, media, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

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
                """SELECT p.* FROM recipe_bake_posts p JOIN media_items m ON m.id=p.media_id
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
