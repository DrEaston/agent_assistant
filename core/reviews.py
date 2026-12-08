"""Private structured review data shared by Studio, Assistant, and future apps.

This module stores only the review representation. The phone workflow and connector methods are added in the
later delivery step from docs/laptop_work_routing_plan.md.
"""

import json


SCHEMA = """
CREATE TABLE IF NOT EXISTS structured_review_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS structured_review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_set_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    prompt TEXT DEFAULT '',
    proposed_json TEXT DEFAULT 'null',
    decision TEXT DEFAULT '',
    changed_json TEXT DEFAULT 'null',
    decided_at TEXT,
    UNIQUE(review_set_id, position)
);
"""


class ReviewStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def create(self, user_id, source_type, source_id, title, items):
        """Create a private review set with JSON-safe proposed values; returns its id."""
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO structured_review_sets (user_id, source_type, source_id, title) VALUES (?, ?, ?, ?)",
            (int(user_id), str(source_type)[:40], str(source_id)[:120], str(title)[:200]))
        for position, item in enumerate(items):
            conn.execute(
                "INSERT INTO structured_review_items (review_set_id, position, prompt, proposed_json) "
                "VALUES (?, ?, ?, ?)",
                (cur.lastrowid, position, str(item.get("prompt") or "")[:2000],
                 json.dumps(item.get("proposed"), ensure_ascii=False)))
        self.db._commit()
        return cur.lastrowid

    def get(self, review_set_id, user_id):
        row = self._conn().execute(
            "SELECT * FROM structured_review_sets WHERE id = ? AND user_id = ?", (review_set_id, user_id)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["items"] = []
        for item in self._conn().execute(
                "SELECT * FROM structured_review_items WHERE review_set_id = ? ORDER BY position", (review_set_id,)):
            shaped = dict(item)
            shaped["proposed"] = json.loads(shaped.pop("proposed_json") or "null")
            shaped["changed"] = json.loads(shaped.pop("changed_json") or "null")
            out["items"].append(shaped)
        return out
