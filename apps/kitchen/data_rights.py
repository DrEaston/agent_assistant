"""Scoped Kitchen exports and non-destructive account-removal requests."""

import json
from datetime import datetime, timezone

from apps.kitchen import onboarding


REMOVAL_SCHEMA = """CREATE TABLE IF NOT EXISTS kitchen_removal_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    requested_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    document_version TEXT NOT NULL,
    UNIQUE(user_id, state)
)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dicts(rows):
    return [dict(row) for row in rows]


class KitchenDataRights:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        conn = self.db.connect()
        conn.execute(REMOVAL_SCHEMA)
        return conn

    def export(self, user_id):
        """Return only Kitchen records owned by, or explicitly shared with, one cook."""
        conn = self.db.connect()
        owned_meals = _dicts(conn.execute(
            "SELECT id, title, ingredients_text, instructions_text, status, visibility, "
            "created_at, updated_at FROM recipe_complete_meals WHERE user_id=? ORDER BY id",
            (user_id,),
        ).fetchall())
        shared_meals = _dicts(conn.execute(
            "SELECT m.id, m.title, m.ingredients_text, m.instructions_text, m.status, "
            "m.visibility, m.created_at, m.updated_at, s.owner_user_id, s.permission "
            "FROM recipe_complete_meals m JOIN recipe_shares s ON s.recipe_kind='meal' "
            "AND s.recipe_id=m.id WHERE s.shared_with_user_id=? ORDER BY m.id",
            (user_id,),
        ).fetchall())
        owned_components = _dicts(conn.execute(
            "SELECT id, source_meal_id, title, component_type, ingredients_text, "
            "instructions_text, status, visibility, created_at, updated_at "
            "FROM recipe_components WHERE user_id=? ORDER BY id",
            (user_id,),
        ).fetchall())
        shared_components = _dicts(conn.execute(
            "SELECT c.id, c.source_meal_id, c.title, c.component_type, c.ingredients_text, "
            "c.instructions_text, c.status, c.visibility, c.created_at, c.updated_at, "
            "s.owner_user_id, s.permission FROM recipe_components c JOIN recipe_shares s "
            "ON s.recipe_kind='component' AND s.recipe_id=c.id "
            "WHERE s.shared_with_user_id=? ORDER BY c.id",
            (user_id,),
        ).fetchall())
        for row in owned_meals + owned_components:
            row["provenance"] = "owned"
        for row in shared_meals + shared_components:
            row["provenance"] = "shared_with_you"

        def own(table, columns):
            return _dicts(conn.execute(
                f"SELECT {columns} FROM {table} WHERE user_id=? ORDER BY id", (user_id,)
            ).fetchall())

        consent = onboarding.Consent(self.db).get(user_id)
        if consent:
            consent.pop("user_id", None)
        return {
            "schema": "dieter.kitchen.export",
            "version": 1,
            "generated_at": _now(),
            "scope": "Kitchen records owned by you and recipes explicitly shared with you",
            "consent": consent,
            "recipes": owned_meals + shared_meals,
            "components": owned_components + shared_components,
            "meal_plan": own(
                "recipe_meal_plan_items",
                "id, source_kind, source_id, title, component_ids_json, status, created_at, cooked_at",
            ),
            "grocery_lists": own(
                "recipe_grocery_lists",
                "id, title, meal_plan_item_ids_json, items_json, status, created_at",
            ),
        }

    def pending_removal(self, user_id):
        row = self._conn().execute(
            "SELECT id, state, requested_at, updated_at, document_version "
            "FROM kitchen_removal_requests WHERE user_id=? AND state='pending'", (user_id,)
        ).fetchone()
        return dict(row) if row else None

    def request_removal(self, user_id):
        """Record an idempotent request; this deliberately deletes nothing."""
        now = _now()
        conn = self._conn()
        conn.execute(
            "INSERT OR IGNORE INTO kitchen_removal_requests "
            "(user_id, state, requested_at, updated_at, document_version) "
            "VALUES (?, 'pending', ?, ?, ?)",
            (user_id, now, now, onboarding.PRIVACY_VERSION),
        )
        self.db._commit()
        return self.pending_removal(user_id)


def export_json(data):
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
