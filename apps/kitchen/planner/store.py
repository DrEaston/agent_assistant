"""Persistent weekly proposals and deterministic recipe ranking."""

import json
import re
from datetime import date, timedelta

from database import get_current_user_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_week_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    week_of TEXT NOT NULL,
    meal_ids_json TEXT NOT NULL DEFAULT '[]',
    used_at TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, week_of)
);
"""

NEGATIVE = ("didn't like", "did not like", "bad", "skip", "never again")
POSITIVE = ("liked", "love", "great", "good", "favorite")
PROTEINS = ("chicken", "pork", "beef", "turkey", "sausage", "salmon", "fish", "shrimp")


def next_week(today=None):
    today = today or date.today()
    monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
    return monday.isoformat()


def saturday_morning(now):
    """The hourly job may send once during Saturday morning (the notification key deduplicates it)."""
    return now.weekday() == 5 and 6 <= now.hour < 12


def _protein(meal):
    text = f"{meal.get('title', '')} {meal.get('ingredients_text', '')}".lower()
    return next((word for word in PROTEINS if re.search(rf"\b{word}\b", text)), "")


def rank_meals(meals, recent_ids=(), feedback=(), count=7, exclude=(), personal_scores=None,
               hard_excluded=()):
    """Best varied choices first, optionally using taste-v1 scores for this cook.

    ``personal_scores`` is deliberately supplied by the caller: this pure planner never reads another
    person's profile. Hard exclusions remain ineligible regardless of every other score.
    """
    recent = {int(i) for i in recent_ids if i}
    excluded = {int(i) for i in exclude if i} | {int(i) for i in hard_excluded if i}
    notes = {}
    for row in feedback:
        if row.get("source_id"):
            notes.setdefault(int(row["source_id"]), []).append((row.get("feedback") or "").lower())
    candidates = []
    for meal in meals:
        meal_id = int(meal["id"])
        joined = " ".join(notes.get(meal_id, ()))
        if meal_id in recent or meal_id in excluded or any(word in joined for word in NEGATIVE):
            continue
        if personal_scores is not None:
            score = float(personal_scores.get(meal_id, 0.0))
        else:
            score = (20 if meal.get("is_favorite") else 0) + (5 if any(word in joined for word in POSITIVE) else 0)
        candidates.append((score, (meal.get("display_title") or meal.get("title") or "").lower(), meal))
    candidates.sort(key=lambda item: (-item[0], item[1], int(item[2]["id"])))
    chosen, protein_counts = [], {}
    while candidates and len(chosen) < max(1, min(int(count), 21)):
        best = min(candidates, key=lambda item: (protein_counts.get(_protein(item[2]), 0) if _protein(item[2]) else 0,
                                                  -item[0], item[1], int(item[2]["id"])))
        candidates.remove(best)
        chosen.append(best[2])
        protein = _protein(best[2])
        if protein:
            protein_counts[protein] = protein_counts.get(protein, 0) + 1
    return chosen


class PlannerStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            self.db._commit()
            self._ready = True
        return conn

    def get(self, week_of):
        row = self._conn().execute(
            "SELECT * FROM kitchen_week_proposals WHERE user_id = ? AND week_of = ?",
            (get_current_user_id(), week_of)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["meal_ids"] = [int(i) for i in json.loads(data["meal_ids_json"] or "[]")]
        return data

    def save(self, week_of, meal_ids):
        self._conn().execute(
            """INSERT INTO kitchen_week_proposals (user_id, week_of, meal_ids_json)
               VALUES (?, ?, ?) ON CONFLICT(user_id, week_of) DO UPDATE SET meal_ids_json=excluded.meal_ids_json,
               used_at=''""", (get_current_user_id(), week_of, json.dumps([int(i) for i in meal_ids])))
        self.db._commit()
        return self.get(week_of)

    def mark_used(self, week_of):
        self._conn().execute("UPDATE kitchen_week_proposals SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND week_of=?",
                             (get_current_user_id(), week_of))
        self.db._commit()

    def history(self, days=14):
        rows = self._conn().execute(
            """SELECT DISTINCT source_id FROM recipe_meal_plan_items
               WHERE source_kind='complete_meal' AND source_id IS NOT NULL
               AND (datetime(created_at) >= datetime('now', ?) OR datetime(cooked_at) >= datetime('now', ?))
               AND (? IS NULL OR user_id=?)""", (f"-{days} days", f"-{days} days", get_current_user_id(), get_current_user_id())).fetchall()
        return [row[0] for row in rows]

    def feedback(self):
        rows = self._conn().execute(
            "SELECT source_id, feedback FROM recipe_meal_feedback WHERE (? IS NULL OR user_id=?) ORDER BY id DESC",
            (get_current_user_id(), get_current_user_id())).fetchall()
        return [dict(row) for row in rows]
