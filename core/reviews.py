"""Private structured review data shared by Studio, Assistant, and future apps.

This module stores only the review representation. The phone workflow and connector methods are added in the
later delivery step from docs/laptop_work_routing_plan.md.
"""

import json


class Invalid(ValueError):
    pass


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

    def put(self, user_id, source_type, source_id, title, items):
        """Create or replace the still-private review set for one originating piece of work."""
        source_type, source_id = str(source_type)[:40], str(source_id)[:120]
        items = list(items or [])
        if not source_type or not source_id:
            raise Invalid("source_type and source_id are required.")
        if not items or len(items) > 200:
            raise Invalid("Give between 1 and 200 review items.")
        clean = []
        for item in items:
            if not isinstance(item, dict) or not str(item.get("prompt") or "").strip():
                raise Invalid("Every review item needs a prompt.")
            try:
                json.dumps(item.get("proposed"), ensure_ascii=False)
            except (TypeError, ValueError):
                raise Invalid("Every proposed value must be JSON-safe.")
            clean.append(item)
        conn = self._conn()
        existing = conn.execute(
            "SELECT id FROM structured_review_sets WHERE user_id = ? AND source_type = ? AND source_id = ? "
            "ORDER BY id DESC LIMIT 1", (int(user_id), source_type, source_id)).fetchone()
        if not existing:
            return self.create(user_id, source_type, source_id, title, clean)
        review_id = existing["id"]
        conn.execute("UPDATE structured_review_sets SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                     (str(title or "")[:200], review_id))
        conn.execute("DELETE FROM structured_review_items WHERE review_set_id = ?", (review_id,))
        for position, item in enumerate(clean):
            conn.execute(
                "INSERT INTO structured_review_items (review_set_id, position, prompt, proposed_json) VALUES (?, ?, ?, ?)",
                (review_id, position, str(item["prompt"]).strip()[:2000],
                 json.dumps(item.get("proposed"), ensure_ascii=False)))
        self.db._commit()
        return review_id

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

    def decide(self, review_set_id, user_id, item_id, decision, changed=None):
        review = self.get(review_set_id, user_id)
        if not review:
            raise Invalid("Review not found.")
        item = next((item for item in review["items"] if item["id"] == int(item_id)), None)
        if not item:
            raise Invalid("Review item not found.")
        if decision not in ("keep", "change"):
            raise Invalid("Choose Keep or Change.")
        if decision == "change" and (changed is None or changed == ""):
            raise Invalid("Enter the changed answer.")
        try:
            value = json.dumps(changed if decision == "change" else None, ensure_ascii=False)
        except (TypeError, ValueError):
            raise Invalid("The changed answer must be JSON-safe.")
        self._conn().execute(
            "UPDATE structured_review_items SET decision = ?, changed_json = ?, decided_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND review_set_id = ?", (decision, value, item["id"], review_set_id))
        self._conn().execute("UPDATE structured_review_sets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (review_set_id,))
        self.db._commit()
        return self.get(review_set_id, user_id)

    @staticmethod
    def summary(review):
        decided = sum(bool(item.get("decision")) for item in review["items"])
        return dict(review, decided=decided, total=len(review["items"]), complete=decided == len(review["items"]))
