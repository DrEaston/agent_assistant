"""Private Kitchen friendships, favorites, and explicit friends-only recipe sharing."""

from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_friendships (
    user_low_id INTEGER NOT NULL REFERENCES users(id),
    user_high_id INTEGER NOT NULL REFERENCES users(id),
    requester_user_id INTEGER NOT NULL REFERENCES users(id),
    state TEXT NOT NULL CHECK (state IN ('pending', 'accepted', 'declined')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_low_id, user_high_id),
    CHECK (user_low_id < user_high_id),
    CHECK (requester_user_id IN (user_low_id, user_high_id))
);
CREATE INDEX IF NOT EXISTS kitchen_friendships_requester
    ON kitchen_friendships(requester_user_id, state);
CREATE TABLE IF NOT EXISTS kitchen_friend_recipe_shares (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (recipe_kind, recipe_id)
);
CREATE INDEX IF NOT EXISTS kitchen_friend_recipe_shares_owner
    ON kitchen_friend_recipe_shares(owner_user_id, recipe_kind, recipe_id);
"""


class FriendsError(ValueError):
    pass


class KitchenFriends:
    """The single policy boundary for Kitchen's social recipe features."""
    DAILY_REQUEST_LIMIT = 15

    def __init__(self, db):
        self.db = db
        self._ready = False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("kitchen_friends", SCHEMA)
            self._ready = True
        return self.db.connect()

    @staticmethod
    def _pair(one, two):
        one, two = int(one), int(two)
        return (min(one, two), max(one, two))

    def request_by_email(self, email, user_id=None):
        """Request an exact existing active account, without revealing whether it exists."""
        user_id = get_current_user_id() if user_id is None else user_id
        email = str(email or "").strip().lower()
        if not user_id or not email:
            return False
        role = self._conn().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if not (role and role["role"] == "admin"):
            count = self._conn().execute(
                "SELECT COUNT(*) FROM kitchen_friendships WHERE requester_user_id=? AND created_at>=datetime('now','-1 day')",
                (user_id,),
            ).fetchone()[0]
            if count >= self.DAILY_REQUEST_LIMIT:
                raise FriendsError("You've reached today's friend request limit. Try again tomorrow.")
        target = self._conn().execute(
            "SELECT id FROM users WHERE lower(email) = ? AND status = 'active'", (email,)
        ).fetchone()
        if not target or target["id"] == user_id:
            return False
        low, high = self._pair(user_id, target["id"])
        current = self._conn().execute(
            "SELECT state FROM kitchen_friendships WHERE user_low_id = ? AND user_high_id = ?", (low, high)
        ).fetchone()
        if current and current["state"] in ("pending", "accepted"):
            return True
        self._conn().execute(
            """INSERT INTO kitchen_friendships
               (user_low_id, user_high_id, requester_user_id, state)
               VALUES (?, ?, ?, 'pending')
               ON CONFLICT(user_low_id, user_high_id) DO UPDATE SET
                 requester_user_id = excluded.requester_user_id, state = 'pending',
                 updated_at = CURRENT_TIMESTAMP""",
            (low, high, user_id),
        )
        self.db._commit()
        return True

    def _transition(self, other_user_id, action, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        if not user_id or int(other_user_id) == int(user_id):
            return False
        low, high = self._pair(user_id, other_user_id)
        row = self._conn().execute(
            """SELECT requester_user_id, state FROM kitchen_friendships
               WHERE user_low_id = ? AND user_high_id = ?""", (low, high)
        ).fetchone()
        if not row:
            return False
        requester = row["requester_user_id"]
        allowed = ((action in ("accept", "decline") and row["state"] == "pending" and requester != user_id)
                   or (action == "cancel" and row["state"] == "pending" and requester == user_id)
                   or (action == "remove" and row["state"] == "accepted"))
        if not allowed:
            return False
        if action == "accept":
            self._conn().execute(
                """UPDATE kitchen_friendships SET state = 'accepted', updated_at = CURRENT_TIMESTAMP
                   WHERE user_low_id = ? AND user_high_id = ? AND state = 'pending'""", (low, high)
            )
        elif action == "decline":
            self._conn().execute(
                """UPDATE kitchen_friendships SET state = 'declined', updated_at = CURRENT_TIMESTAMP
                   WHERE user_low_id = ? AND user_high_id = ? AND state = 'pending'""", (low, high)
            )
        else:
            self._conn().execute(
                "DELETE FROM kitchen_friendships WHERE user_low_id = ? AND user_high_id = ?", (low, high)
            )
        self.db._commit()
        return True

    def accept(self, other_user_id, user_id=None):
        return self._transition(other_user_id, "accept", user_id)

    def decline(self, other_user_id, user_id=None):
        return self._transition(other_user_id, "decline", user_id)

    def cancel(self, other_user_id, user_id=None):
        return self._transition(other_user_id, "cancel", user_id)

    def remove(self, other_user_id, user_id=None):
        return self._transition(other_user_id, "remove", user_id)

    def accepted(self, one_user_id, other_user_id):
        if not one_user_id or not other_user_id or int(one_user_id) == int(other_user_id):
            return False
        low, high = self._pair(one_user_id, other_user_id)
        return self._conn().execute(
            """SELECT 1 FROM kitchen_friendships
               WHERE user_low_id = ? AND user_high_id = ? AND state = 'accepted'""", (low, high)
        ).fetchone() is not None

    def relationships(self, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        if not user_id:
            return {"incoming": [], "sent": [], "friends": []}
        rows = self._conn().execute(
            """SELECT f.requester_user_id, f.state,
                      CASE WHEN f.user_low_id = ? THEN f.user_high_id ELSE f.user_low_id END AS other_id,
                      u.display_name
               FROM kitchen_friendships f
               JOIN users u ON u.id = CASE WHEN f.user_low_id = ? THEN f.user_high_id ELSE f.user_low_id END
               WHERE f.user_low_id = ? OR f.user_high_id = ?
               ORDER BY lower(COALESCE(NULLIF(u.display_name, ''), 'Kitchen friend')), u.id""",
            (user_id, user_id, user_id, user_id),
        ).fetchall()
        out = {"incoming": [], "sent": [], "friends": []}
        for row in rows:
            item = {"id": row["other_id"], "name": row["display_name"] or "Kitchen friend"}
            if row["state"] == "accepted":
                out["friends"].append(item)
            elif row["state"] == "pending":
                out["sent" if row["requester_user_id"] == user_id else "incoming"].append(item)
        return out

    def friend_share_active(self, recipe_kind, recipe_id, viewer_user_id, owner_user_id):
        if not self.accepted(viewer_user_id, owner_user_id):
            return False
        return self._conn().execute(
            """SELECT 1 FROM kitchen_friend_recipe_shares s
               JOIN recipe_maintenance m
                 ON m.recipe_kind = s.recipe_kind AND m.recipe_id = s.recipe_id
               WHERE s.recipe_kind = ? AND s.recipe_id = ? AND s.owner_user_id = ?
                 AND m.maintainer_user_id = s.owner_user_id""",
            (recipe_kind, recipe_id, owner_user_id),
        ).fetchone() is not None

    def set_friend_share(self, recipe_kind, recipe_id, enabled, owner_user_id):
        from apps.kitchen.cookbooks import CookbookStore
        cookbook = CookbookStore(self.db)
        if not cookbook.is_owner(recipe_kind, recipe_id, owner_user_id):
            return False
        maintenance = cookbook.maintenance(recipe_kind, recipe_id, owner_user_id)
        if enabled and (not maintenance or maintenance.get("status") != "maintained"):
            return False
        conn = self._conn()
        if enabled:
            conn.execute(
                """INSERT INTO kitchen_friend_recipe_shares (recipe_kind, recipe_id, owner_user_id)
                   VALUES (?, ?, ?) ON CONFLICT(recipe_kind, recipe_id) DO UPDATE SET
                   owner_user_id = excluded.owner_user_id""", (recipe_kind, recipe_id, owner_user_id)
            )
        else:
            conn.execute(
                """DELETE FROM kitchen_friend_recipe_shares
                   WHERE recipe_kind = ? AND recipe_id = ? AND owner_user_id = ?""",
                (recipe_kind, recipe_id, owner_user_id),
            )
        self.db._commit()
        return True

    def is_friend_shared(self, recipe_kind, recipe_id, owner_user_id):
        return self._conn().execute(
            """SELECT 1 FROM kitchen_friend_recipe_shares
               WHERE recipe_kind = ? AND recipe_id = ? AND owner_user_id = ?""",
            (recipe_kind, recipe_id, owner_user_id),
        ).fetchone() is not None

    def set_favorite(self, recipe_kind, recipe_id, enabled, user_id, can_view):
        conn = self._conn()
        if enabled and not can_view(recipe_kind, recipe_id, user_id):
            return False
        if enabled:
            conn.execute(
                """INSERT OR IGNORE INTO recipe_favorites (user_id, recipe_kind, recipe_id)
                   VALUES (?, ?, ?)""", (user_id, recipe_kind, recipe_id)
            )
        else:
            conn.execute(
                """DELETE FROM recipe_favorites
                   WHERE user_id = ? AND recipe_kind = ? AND recipe_id = ?""",
                (user_id, recipe_kind, recipe_id),
            )
        self.db._commit()
        return True

    def favorite_ids(self, recipe_kind, user_id):
        return {row["recipe_id"] for row in self._conn().execute(
            """SELECT recipe_id FROM recipe_favorites
               WHERE user_id = ? AND recipe_kind = ? ORDER BY id DESC""",
            (user_id, recipe_kind),
        ).fetchall()}

    def friend_shared_meals(self, user_id):
        """Return friend-selected and direct meal shares from accepted friends.

        Recipes an owner explicitly selected for all friends are featured first.
        A direct share remains visible here too, without creating a duplicate.
        """
        # Older databases may reach this page before the maintenance schema has
        # been initialized for the request.
        from apps.kitchen.cookbooks import CookbookStore
        CookbookStore(self.db).sync()
        rows = self._conn().execute(
            """SELECT shared.recipe_id, shared.owner_user_id,
                      u.display_name AS owner_name, MAX(shared.featured) AS featured,
                      MAX(shared.shared_at) AS shared_at
               FROM (
                 SELECT s.recipe_id, s.owner_user_id, 1 AS featured, s.created_at AS shared_at
                 FROM kitchen_friend_recipe_shares s
                 WHERE s.recipe_kind = 'meal'
                 UNION ALL
                 SELECT s.recipe_id, s.owner_user_id, 0 AS featured, s.created_at AS shared_at
                 FROM recipe_shares s
                 WHERE s.recipe_kind = 'meal' AND s.shared_with_user_id = ?
               ) shared
               JOIN recipe_maintenance m
                 ON m.recipe_kind = 'meal' AND m.recipe_id = shared.recipe_id
                AND m.maintainer_user_id = shared.owner_user_id
               JOIN users u ON u.id = shared.owner_user_id
               JOIN kitchen_friendships f
                 ON f.user_low_id = MIN(?, shared.owner_user_id)
                AND f.user_high_id = MAX(?, shared.owner_user_id)
                AND f.state = 'accepted'
               WHERE shared.owner_user_id != ?
               GROUP BY shared.recipe_id, shared.owner_user_id, u.display_name
               ORDER BY featured DESC, shared_at DESC, shared.recipe_id DESC""",
            (user_id, user_id, user_id, user_id),
        ).fetchall()
        return [{"id": row["recipe_id"], "owner_id": row["owner_user_id"],
                 "owner_name": row["owner_name"] or "Kitchen friend",
                 "featured": bool(row["featured"])} for row in rows]
