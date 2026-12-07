"""Small, read-only prompts that an app can add to an Assistant project page."""

import sqlite3

from database import get_current_user_id


CAPSTONE_PROJECT = "dieter capstone"


def for_project(db, project):
    """Return a project-page prompt, or ``None`` when the project has no pending prompt."""
    if (project.get("name") or "").strip().casefold() != CAPSTONE_PROJECT:
        return None

    user_id = get_current_user_id()
    if not user_id:
        return None
    try:
        row = db.connect().execute(
            "SELECT COUNT(*) AS total FROM tr_label_queue q "
            "WHERE q.user_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM tr_run_labels l WHERE l.user_id = q.user_id AND l.workout_id = q.workout_id)",
            (user_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        # The label tables are made on first use, so a new Dieter may not have them yet.
        if "no such table" in str(exc).lower():
            return None
        raise
    count = int(row["total"] or 0)
    if not count:
        return None
    noun, verb = ("run", "needs") if count == 1 else ("runs", "need")
    return {
        "message": f"{count} {noun} {verb} labelling for the capstone.",
        "label": "Label runs",
        "url": "/apps/trainer/labels",
    }
