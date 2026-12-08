"""Capstone session labels derived from the Strava fields Curtis already maintains."""

import json
import re
from collections import Counter

from database import get_current_user_id

LABELS = {"easy": "easy/default", "long": "long", "tempo": "tempo", "threshold": "threshold",
          "strides": "strides", "hill_sprints": "hills/sprints", "short_reps": "short reps",
          "track_reps": "track reps", "race": "race"}
DEFAULT_TITLES = re.compile(r"^(morning|afternoon|evening|lunch|night) (run|trail run)$", re.I)


def _description(raw):
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    return str(detail.get("description") or summary.get("description") or data.get("description") or "")


def classify(row):
    """Return a reproducible session label and any rep count/distance stated by Strava."""
    title = str(row.get("title") or "")
    text = f"{title} {_description(row.get('raw_json'))}".lower()
    category = str(row.get("workout_category") or "").lower()
    count_match = re.search(r"\b(\d{1,2})\s*[x×]\s*(\d{2,4})?\b", text)
    count = int(count_match.group(1)) if count_match else None
    metres = int(count_match.group(2)) if count_match and count_match.group(2) else None
    if metres is None:
        distance_match = re.search(r"\b(\d{2,4})s\b", text)
        metres = int(distance_match.group(1)) if distance_match else None
    rules = (("race", r"\b(race|5k|10k|half marathon|marathon)\b"),
             ("hill_sprints", r"\b(hill\s*sprints?|hillz|hilly|hills?)\b"),
             ("strides", r"\b(strides?|pickups?)\b"),
             ("threshold", r"\b(threshold|lactate threshold|lt)\b"), ("tempo", r"\btempo\b"),
             ("track_reps", r"\b(track|mile repeats?)\b"),
             ("short_reps", r"\b(repeats?|intervals?|fartlek)\b"),
             ("long", r"\b(long run|longrun)\b"), ("easy", r"\b(easy|ez|recovery)\b"))
    session = next((kind for kind, pattern in rules if re.search(pattern, text)), None)
    session = session or {"run_threshold": "threshold", "run_speed": "short_reps"}.get(category, "easy")
    basis = "default" if session == "easy" and (DEFAULT_TITLES.match(title) or category == "run") else "strava"
    return {"session_type": session, "reps": count, "rep_metres": metres, "basis": basis}


def summary(db):
    user = get_current_user_id()
    if not user:
        return {"total": 0, "counts": {}}
    conn = db.connect()
    columns = {row[1] for row in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
    current = " AND COALESCE(strava_deleted_at, '') = ''" if "strava_deleted_at" in columns else ""
    linked = " OR (source = 'coros' AND COALESCE(strava_external_id, '') != '')" \
        if "strava_external_id" in columns else ""
    raw = "COALESCE(NULLIF(strava_raw_json, '{}'), raw_json)" if "strava_raw_json" in columns else "raw_json"
    rows = conn.execute(
        f"SELECT title, workout_category, {raw} AS raw_json FROM trainer_imported_workouts "
        f"WHERE user_id = ? AND (source = 'strava'{linked}) AND workout_category LIKE 'run%'" + current,
        (user,)).fetchall()
    counts = Counter(classify(dict(row))["session_type"] for row in rows)
    return {"total": len(rows), "counts": dict(counts)}


def summary_text(stats):
    parts = [f"{stats['counts'][key]} {LABELS[key]}" for key in LABELS if stats["counts"].get(key)]
    return f"{stats['total']} Strava runs labelled automatically" + (f": {', '.join(parts)}." if parts else ".")
