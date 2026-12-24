"""Owned cookbook metadata and the single recipe access policy for Kitchen."""

from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_cookbook_entries (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    parent_kind TEXT,
    parent_id INTEGER,
    original_kind TEXT,
    original_id INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (recipe_kind, recipe_id)
);
CREATE INDEX IF NOT EXISTS recipe_cookbook_owner
    ON recipe_cookbook_entries(owner_user_id, recipe_kind, recipe_id);
CREATE TABLE IF NOT EXISTS recipe_cooking_notes (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (recipe_kind, recipe_id, user_id)
);
CREATE TABLE IF NOT EXISTS recipe_cooking_note_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS recipe_maintenance (
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    maintainer_user_id INTEGER REFERENCES users(id),
    claim_eligible INTEGER NOT NULL DEFAULT 0 CHECK (claim_eligible IN (0, 1)),
    established_by TEXT NOT NULL DEFAULT 'owner_backfill',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    claimed_at TEXT,
    PRIMARY KEY (recipe_kind, recipe_id)
);
CREATE INDEX IF NOT EXISTS recipe_maintenance_maintainer
    ON recipe_maintenance(maintainer_user_id, recipe_kind, recipe_id);
CREATE TABLE IF NOT EXISTS recipe_maintenance_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_kind TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

TABLES = {"meal": "recipe_complete_meals", "component": "recipe_components"}


class MaintenanceError(ValueError):
    """A maintenance operation is invalid or not authorized."""


class MaintenanceConflict(MaintenanceError):
    """Another cook changed the maintenance state first."""


class CookbookStore:
    def __init__(self, db):
        self.db = db
        self._ready = False

    def _conn(self):
        if not self._ready:
            self.db.run_schema_once("kitchen_cookbooks", SCHEMA, self._backfill)
            self._ready = True
        return self.db.connect()

    @staticmethod
    def _backfill(conn):
        """Give legacy rows a deterministic owner without changing recipe content."""
        fallback = conn.execute("SELECT MIN(id) FROM users").fetchone()[0]
        if fallback is None:
            return
        for kind, table in TABLES.items():
            conn.execute(
                f"""INSERT OR IGNORE INTO recipe_cookbook_entries
                    (recipe_kind, recipe_id, owner_user_id)
                    SELECT ?, id, COALESCE(user_id, ?) FROM {table}""",
                (kind, fallback),
            )
            conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL", (fallback,))
        conn.execute(
            """INSERT OR IGNORE INTO recipe_maintenance
               (recipe_kind, recipe_id, maintainer_user_id, claim_eligible, established_by)
               SELECT recipe_kind, recipe_id, owner_user_id, 0, 'owner_backfill'
               FROM recipe_cookbook_entries"""
        )

    def sync(self):
        """Add ownership metadata for recipes created through existing import paths."""
        from apps.kitchen.friends import KitchenFriends
        KitchenFriends(self.db)._conn()
        conn = self._conn()
        self._backfill(conn)
        # Unclaimed recipes belong in the shared searchable library, not in a
        # person's Friends feed.  Remove now-redundant Kitchen-member shares
        # when a maintainer releases a recipe.
        has_memberships = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_memberships'"
        ).fetchone()
        if has_memberships:
            conn.execute(
                """DELETE FROM recipe_shares
                   WHERE recipe_kind = 'meal'
                     AND shared_with_user_id IN (
                       SELECT user_id FROM app_memberships WHERE app = 'kitchen'
                     )
                     AND EXISTS (
                       SELECT 1 FROM recipe_maintenance m
                       WHERE m.recipe_kind = recipe_shares.recipe_kind
                         AND m.recipe_id = recipe_shares.recipe_id
                         AND m.maintainer_user_id IS NULL
                     )"""
            )
        conn.execute(
            """DELETE FROM kitchen_friend_recipe_shares
               WHERE recipe_kind = 'meal'
                 AND EXISTS (
                   SELECT 1 FROM recipe_maintenance m
                   WHERE m.recipe_kind = kitchen_friend_recipe_shares.recipe_kind
                     AND m.recipe_id = kitchen_friend_recipe_shares.recipe_id
                     AND m.maintainer_user_id IS NULL
                 )"""
        )
        self.db._commit()

    def owner(self, recipe_kind, recipe_id):
        if recipe_kind not in TABLES:
            return None
        self.sync()
        row = self._conn().execute(
            """SELECT e.owner_user_id, u.display_name
               FROM recipe_cookbook_entries e
               JOIN users u ON u.id = e.owner_user_id
               WHERE e.recipe_kind = ? AND e.recipe_id = ?""",
            (recipe_kind, recipe_id),
        ).fetchone()
        return dict(row) if row else None

    def is_owner(self, recipe_kind, recipe_id, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        owner = self.owner(recipe_kind, recipe_id)
        return bool(owner and user_id is not None and owner["owner_user_id"] == user_id)

    def can_view(self, recipe_kind, recipe_id, user_id=None):
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            return True  # Compatibility for trusted single-user jobs without request context.
        if self.is_owner(recipe_kind, recipe_id, user_id):
            return True
        maintenance = self._conn().execute(
            """SELECT maintainer_user_id, claim_eligible FROM recipe_maintenance
               WHERE recipe_kind = ? AND recipe_id = ?""",
            (recipe_kind, recipe_id),
        ).fetchone()
        if maintenance and (
            maintenance["maintainer_user_id"] == user_id
            or (maintenance["maintainer_user_id"] is None and maintenance["claim_eligible"])
        ):
            return True
        if self._conn().execute(
            """SELECT 1 FROM recipe_shares
               WHERE recipe_kind = ? AND recipe_id = ? AND shared_with_user_id = ?""",
            (recipe_kind, recipe_id, user_id),
        ).fetchone() is not None:
            return True
        owner = self.owner(recipe_kind, recipe_id)
        if not owner:
            return False
        from apps.kitchen.friends import KitchenFriends
        return KitchenFriends(self.db).friend_share_active(
            recipe_kind, recipe_id, user_id, owner["owner_user_id"]
        )

    def visible_meal_ids(self, user_id=None):
        """Return every meal visible to one cook with a single visibility query."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            return None  # Trusted single-user jobs retain compatibility with can_view().
        self.sync()
        rows = self._conn().execute(
            """SELECT DISTINCT e.recipe_id
               FROM recipe_cookbook_entries e
               LEFT JOIN recipe_shares s
                 ON s.recipe_kind = e.recipe_kind
                AND s.recipe_id = e.recipe_id
                AND s.shared_with_user_id = ?
               LEFT JOIN kitchen_friend_recipe_shares fs
                 ON fs.recipe_kind = e.recipe_kind AND fs.recipe_id = e.recipe_id
                AND fs.owner_user_id = e.owner_user_id
               LEFT JOIN kitchen_friendships f
                 ON f.user_low_id = MIN(?, e.owner_user_id)
                AND f.user_high_id = MAX(?, e.owner_user_id) AND f.state = 'accepted'
               JOIN recipe_maintenance m
                 ON m.recipe_kind = e.recipe_kind AND m.recipe_id = e.recipe_id
               WHERE e.recipe_kind = 'meal'
                 AND (e.owner_user_id = ? OR s.shared_with_user_id IS NOT NULL
                      OR m.maintainer_user_id = ?
                      OR (m.maintainer_user_id IS NULL AND m.claim_eligible = 1)
                      OR (fs.recipe_id IS NOT NULL AND f.user_low_id IS NOT NULL))""",
            (user_id, user_id, user_id, user_id, user_id),
        ).fetchall()
        return {row["recipe_id"] for row in rows}

    def can_copy(self, recipe_kind, recipe_id, user_id=None):
        return self.can_view(recipe_kind, recipe_id, user_id)

    def meal_ranking_states(self, user_id=None):
        """Return safe maintenance/ownership signals for all visible meals in one query."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            return {}
        self.sync()
        rows = self._conn().execute(
            """SELECT DISTINCT e.recipe_id, e.owner_user_id, m.maintainer_user_id,
                              m.claim_eligible, u.display_name AS maintainer_name
               FROM recipe_cookbook_entries e
               JOIN recipe_maintenance m
                 ON m.recipe_kind = e.recipe_kind AND m.recipe_id = e.recipe_id
               LEFT JOIN users u ON u.id = m.maintainer_user_id
               LEFT JOIN recipe_shares s
                 ON s.recipe_kind = e.recipe_kind AND s.recipe_id = e.recipe_id
                AND s.shared_with_user_id = ?
               WHERE e.recipe_kind = 'meal'
                 AND (e.owner_user_id = ? OR s.shared_with_user_id IS NOT NULL
                      OR m.maintainer_user_id = ?
                      OR (m.maintainer_user_id IS NULL AND m.claim_eligible = 1))""",
            (user_id, user_id, user_id),
        ).fetchall()
        states = {}
        for row in rows:
            maintained = row["maintainer_user_id"] is not None
            states[row["recipe_id"]] = {
                "is_owner": row["owner_user_id"] == user_id,
                "maintenance": {
                    "status": "maintained" if maintained else "unclaimed",
                    "maintainer_name": row["maintainer_name"] if maintained else None,
                    "can_claim": bool(not maintained and row["claim_eligible"]),
                    "claim_eligible": bool(row["claim_eligible"]),
                    "recommendation": "claim" if not maintained and row["claim_eligible"] else "private_fork",
                },
            }
        return states

    def maintenance(self, recipe_kind, recipe_id, user_id=None):
        """Return the allowlisted maintenance display state for an accessible recipe."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or recipe_kind not in TABLES:
            return None
        if not self.can_view(recipe_kind, recipe_id, user_id):
            return None
        row = self._conn().execute(
            """SELECT m.maintainer_user_id, m.claim_eligible, m.established_by,
                      u.display_name AS maintainer_name
               FROM recipe_maintenance m
               LEFT JOIN users u ON u.id = m.maintainer_user_id
               WHERE m.recipe_kind = ? AND m.recipe_id = ?""",
            (recipe_kind, recipe_id),
        ).fetchone()
        if not row:
            return None
        maintained = row["maintainer_user_id"] is not None
        return {
            "status": "maintained" if maintained else "unclaimed",
            "maintainer_name": row["maintainer_name"] if maintained else None,
            "can_claim": bool(not maintained and row["claim_eligible"]),
            "claim_eligible": bool(row["claim_eligible"]),
            "recommendation": "claim" if not maintained and row["claim_eligible"] else "private_fork",
        }

    def claim_maintenance(self, recipe_kind, recipe_id, user_id=None):
        """Atomically claim an eligible recipe without changing access or recipe data."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            raise MaintenanceError("sign_in_required")
        if recipe_kind not in TABLES or not self.can_view(recipe_kind, recipe_id, user_id):
            raise MaintenanceError("recipe_not_accessible")
        conn = self._conn()
        current = conn.execute(
            """SELECT maintainer_user_id, claim_eligible FROM recipe_maintenance
               WHERE recipe_kind = ? AND recipe_id = ?""",
            (recipe_kind, recipe_id),
        ).fetchone()
        if not current:
            raise MaintenanceError("recipe_not_found")
        if current["maintainer_user_id"] == user_id:
            return self.maintenance(recipe_kind, recipe_id, user_id)
        if current["maintainer_user_id"] is not None or not current["claim_eligible"]:
            raise MaintenanceConflict("recipe_not_claimable")
        changed = conn.execute(
            """UPDATE recipe_maintenance
               SET maintainer_user_id = ?, claim_eligible = 0,
                   established_by = 'explicit_claim', claimed_at = CURRENT_TIMESTAMP,
                   updated_at = CURRENT_TIMESTAMP
               WHERE recipe_kind = ? AND recipe_id = ?
                 AND maintainer_user_id IS NULL AND claim_eligible = 1""",
            (user_id, recipe_kind, recipe_id),
        ).rowcount
        if changed != 1:
            raise MaintenanceConflict("recipe_claim_conflict")
        conn.execute(
            """INSERT INTO recipe_maintenance_audit
               (recipe_kind, recipe_id, action, actor_user_id) VALUES (?, ?, 'claimed', ?)""",
            (recipe_kind, recipe_id, user_id),
        )
        self.db._commit()
        return self.maintenance(recipe_kind, recipe_id, user_id)

    def reconcile_my_maintenance(self, keep_recipe_ids, apply=False, user_id=None):
        """Preview or apply an exact personal maintenance set without changing ownership or access."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            raise MaintenanceError("sign_in_required")
        try:
            keep_ids = {int(recipe_id) for recipe_id in keep_recipe_ids}
        except (TypeError, ValueError):
            raise MaintenanceError("recipe_ids_must_be_integers") from None
        if not keep_ids:
            raise MaintenanceError("at_least_one_recipe_required")

        self.sync()
        conn = self._conn()
        placeholders = ",".join("?" for _ in keep_ids)
        rows = conn.execute(
            f"""SELECT e.recipe_id, e.owner_user_id, m.maintainer_user_id,
                       m.claim_eligible,
                       COALESCE(NULLIF(r.edited_title, ''), r.title, 'Recipe') AS title
                FROM recipe_cookbook_entries e
                JOIN recipe_maintenance m
                  ON m.recipe_kind = e.recipe_kind AND m.recipe_id = e.recipe_id
                JOIN recipe_complete_meals r ON r.id = e.recipe_id
                LEFT JOIN recipe_shares s
                  ON s.recipe_kind = e.recipe_kind AND s.recipe_id = e.recipe_id
                 AND s.shared_with_user_id = ?
                WHERE e.recipe_kind = 'meal' AND e.recipe_id IN ({placeholders})
                  AND (e.owner_user_id = ? OR s.shared_with_user_id IS NOT NULL)""",
            (user_id, *sorted(keep_ids), user_id),
        ).fetchall()
        found = {row["recipe_id"]: row for row in rows}
        missing = sorted(keep_ids - set(found))
        conflicts = sorted(
            recipe_id for recipe_id, row in found.items()
            if row["maintainer_user_id"] not in (None, user_id)
        )
        ineligible = sorted(
            recipe_id for recipe_id, row in found.items()
            if row["maintainer_user_id"] is None and not row["claim_eligible"]
        )
        if missing:
            raise MaintenanceError("recipes_not_accessible:" + ",".join(map(str, missing)))
        if conflicts or ineligible:
            blocked = sorted(set(conflicts + ineligible))
            raise MaintenanceConflict("recipes_not_claimable:" + ",".join(map(str, blocked)))

        released = conn.execute(
            f"""SELECT m.recipe_id,
                       COALESCE(NULLIF(r.edited_title, ''), r.title, 'Recipe') AS title
                FROM recipe_maintenance m
                JOIN recipe_complete_meals r ON r.id = m.recipe_id
                WHERE m.recipe_kind = 'meal' AND m.maintainer_user_id = ?
                  AND m.recipe_id NOT IN ({placeholders})
                ORDER BY m.recipe_id""",
            (user_id, *sorted(keep_ids)),
        ).fetchall()
        result = {
            "dry_run": not apply,
            "kept": [{"id": row["recipe_id"], "title": row["title"]}
                     for row in sorted(rows, key=lambda item: item["recipe_id"])],
            "released": [{"id": row["recipe_id"], "title": row["title"]} for row in released],
        }
        if not apply:
            return result

        conn.execute("SAVEPOINT reconcile_my_maintenance")
        try:
            for recipe_id in sorted(keep_ids):
                changed = conn.execute(
                    """UPDATE recipe_maintenance
                       SET maintainer_user_id = ?, claim_eligible = 0,
                           established_by = CASE WHEN maintainer_user_id IS NULL
                                                THEN 'explicit_claim' ELSE established_by END,
                           claimed_at = CASE WHEN maintainer_user_id IS NULL
                                             THEN CURRENT_TIMESTAMP ELSE claimed_at END,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE recipe_kind = 'meal' AND recipe_id = ?
                         AND (maintainer_user_id = ? OR
                              (maintainer_user_id IS NULL AND claim_eligible = 1))""",
                    (user_id, recipe_id, user_id),
                ).rowcount
                if changed != 1:
                    raise MaintenanceConflict("recipe_claim_conflict")
            for row in released:
                conn.execute(
                    """UPDATE recipe_maintenance
                       SET maintainer_user_id = NULL, claim_eligible = 1,
                           established_by = 'explicit_release', claimed_at = NULL,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE recipe_kind = 'meal' AND recipe_id = ? AND maintainer_user_id = ?""",
                    (row["recipe_id"], user_id),
                )
                conn.execute(
                    """INSERT INTO recipe_maintenance_audit
                       (recipe_kind, recipe_id, action, actor_user_id)
                       VALUES ('meal', ?, 'released', ?)""",
                    (row["recipe_id"], user_id),
                )
            conn.execute("RELEASE SAVEPOINT reconcile_my_maintenance")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT reconcile_my_maintenance")
            conn.execute("RELEASE SAVEPOINT reconcile_my_maintenance")
            raise
        self.db._commit()
        result["dry_run"] = False
        return result

    def cooking_note(self, recipe_kind, recipe_id, user_id=None):
        """Return only the active cook's note for a recipe they can currently view."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not self.can_view(recipe_kind, recipe_id, user_id):
            return ""
        row = self._conn().execute(
            """SELECT note FROM recipe_cooking_notes
               WHERE recipe_kind = ? AND recipe_id = ? AND user_id = ?""",
            (recipe_kind, recipe_id, user_id),
        ).fetchone()
        return row["note"] if row else ""

    def cooking_note_history(self, recipe_kind, recipe_id, user_id=None):
        """Return the active cook's private note history, newest first."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not self.can_view(recipe_kind, recipe_id, user_id):
            return []
        rows = self._conn().execute(
            """SELECT note, created_at FROM recipe_cooking_note_history
               WHERE recipe_kind = ? AND recipe_id = ? AND user_id = ?
               ORDER BY id DESC""",
            (recipe_kind, recipe_id, user_id),
        ).fetchall()
        return [dict(row) for row in rows]

    def save_cooking_note(self, recipe_kind, recipe_id, note, user_id=None):
        """Save a private note without exposing it to the recipe owner or other recipients."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not self.can_view(recipe_kind, recipe_id, user_id):
            return False
        note = str(note or "").strip()[:4000]
        current = self.cooking_note(recipe_kind, recipe_id, user_id)
        if current == note:
            return True
        conn = self._conn()
        conn.execute(
            """INSERT INTO recipe_cooking_notes
               (recipe_kind, recipe_id, user_id, note, updated_at)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(recipe_kind, recipe_id, user_id) DO UPDATE SET
                 note = excluded.note, updated_at = CURRENT_TIMESTAMP""",
            (recipe_kind, recipe_id, user_id, note),
        )
        conn.execute(
            """INSERT INTO recipe_cooking_note_history
               (recipe_kind, recipe_id, user_id, note) VALUES (?, ?, ?, ?)""",
            (recipe_kind, recipe_id, user_id, note),
        )
        self.db._commit()
        return True

    def lineage(self, recipe_kind, recipe_id, user_id=None):
        """Return safe attribution for a personal copy, linking only to a visible parent."""
        if recipe_kind not in TABLES:
            return None
        self.sync()
        row = self._conn().execute(
            """SELECT e.parent_kind, e.parent_id, e.original_kind, e.original_id,
                      u.display_name AS parent_owner_name
               FROM recipe_cookbook_entries e
               LEFT JOIN recipe_cookbook_entries p
                 ON p.recipe_kind = e.parent_kind AND p.recipe_id = e.parent_id
               LEFT JOIN users u ON u.id = p.owner_user_id
               WHERE e.recipe_kind = ? AND e.recipe_id = ?""",
            (recipe_kind, recipe_id),
        ).fetchone()
        if not row or row["parent_id"] is None:
            return None
        result = dict(row)
        result["parent_visible"] = self.can_view(row["parent_kind"], row["parent_id"], user_id)
        return result

    def copy_meal(self, meal_id, user_id=None):
        """Copy a visible meal into the active cook's library without changing its source."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None or not self.can_copy("meal", meal_id, user_id):
            return None
        conn = self._conn()
        source = conn.execute(
            """SELECT *, COALESCE(NULLIF(edited_title, ''), title) AS copy_title,
                      COALESCE(NULLIF(edited_ingredients_text, ''), ingredients_text) AS copy_ingredients,
                      COALESCE(NULLIF(edited_instructions_text, ''), instructions_text) AS copy_instructions
               FROM recipe_complete_meals WHERE id = ?""",
            (meal_id,),
        ).fetchone()
        if not source:
            return None
        parent = conn.execute(
            """SELECT original_kind, original_id FROM recipe_cookbook_entries
               WHERE recipe_kind = 'meal' AND recipe_id = ?""",
            (meal_id,),
        ).fetchone()
        original_kind = parent["original_kind"] if parent and parent["original_kind"] else "meal"
        original_id = parent["original_id"] if parent and parent["original_id"] else meal_id
        source_group_id = conn.execute(
            "SELECT COALESCE(MIN(source_group_id), 0) - 1 FROM recipe_complete_meals"
        ).fetchone()[0]
        cursor = conn.execute(
            """INSERT INTO recipe_complete_meals
               (source_group_id, source_kind, title, ingredients_text, instructions_text,
                status, quality_notes_json, updated_at, user_id, visibility)
               VALUES (?, 'saved', ?, ?, ?, 'ready', '[]', CURRENT_TIMESTAMP, ?, 'private')""",
            (source_group_id, source["copy_title"], source["copy_ingredients"],
             source["copy_instructions"], user_id),
        )
        copy_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO recipe_cookbook_entries
               (recipe_kind, recipe_id, owner_user_id, parent_kind, parent_id, original_kind, original_id)
               VALUES ('meal', ?, ?, 'meal', ?, ?, ?)""",
            (copy_id, user_id, meal_id, original_kind, original_id),
        )
        conn.execute(
            """INSERT INTO recipe_change_log
               (recipe_kind, recipe_id, summary, changed_fields_json, before_json, after_json, model, user_id)
               VALUES ('meal', ?, 'Saved as an independent variation', '["created_from"]', '{}', ?, 'dieter', ?)""",
            (copy_id, '{"created_from": "meal:%s"}' % meal_id, user_id),
        )
        self.db._commit()
        return copy_id

    def copy_shared_meal(self, meal_id, recipe, title="", user_id=None):
        """Save only a public snapshot's allowlisted fields as a private owned fork."""
        user_id = get_current_user_id() if user_id is None else user_id
        if user_id is None:
            return None
        source = self.owner("meal", meal_id)
        if source is None:
            return None
        conn = self._conn()
        parent = conn.execute(
            """SELECT original_kind, original_id FROM recipe_cookbook_entries
               WHERE recipe_kind = 'meal' AND recipe_id = ?""", (meal_id,),
        ).fetchone()
        original_kind = parent["original_kind"] if parent and parent["original_kind"] else "meal"
        original_id = parent["original_id"] if parent and parent["original_id"] else meal_id
        source_group_id = conn.execute(
            "SELECT COALESCE(MIN(source_group_id), 0) - 1 FROM recipe_complete_meals"
        ).fetchone()[0]
        fork_title = str(title or "").strip()[:300] or f"{recipe.title} — my version"
        cursor = conn.execute(
            """INSERT INTO recipe_complete_meals
               (source_group_id, source_kind, title, ingredients_text, instructions_text,
                status, quality_notes_json, updated_at, user_id, visibility)
               VALUES (?, 'saved', ?, ?, ?, 'ready', '[]', CURRENT_TIMESTAMP, ?, 'private')""",
            (source_group_id, fork_title, recipe.ingredients, recipe.instructions, user_id),
        )
        copy_id = cursor.lastrowid
        conn.execute(
            """INSERT INTO recipe_cookbook_entries
               (recipe_kind, recipe_id, owner_user_id, parent_kind, parent_id, original_kind, original_id)
               VALUES ('meal', ?, ?, 'meal', ?, ?, ?)""",
            (copy_id, user_id, meal_id, original_kind, original_id),
        )
        conn.execute(
            """INSERT INTO recipe_change_log
               (recipe_kind, recipe_id, summary, changed_fields_json, before_json, after_json, model, user_id)
               VALUES ('meal', ?, 'Forked from a shared recipe', '["created_from"]', '{}', ?, 'dieter', ?)""",
            (copy_id, '{"created_from": "meal:%s"}' % meal_id, user_id),
        )
        self.db._commit()
        return copy_id

