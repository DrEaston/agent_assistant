"""Assemble and remember read-only Trainer V2 guidance from Trainer-owned data."""

import json
from datetime import timedelta

from . import guidance, recovery, stimulus


SCHEMA = """CREATE TABLE IF NOT EXISTS tr_guidance_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    decision_id TEXT NOT NULL,
    recommendation_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, decision_id)
)"""


def _recovery(checkins):
    if not checkins:
        return "unknown", [], ["recovery_feedback"]
    latest = checkins[0]
    read = str(latest.get("read") or "").lower()
    symptoms = [latest.get("where") or read] if read in ("sore", "hurting") or latest.get("where") else []
    poor = {"rough", "bad", "poor", "drained", "exhausted", "hurting", "sore"}
    good = {"good", "great", "fine", "fresh", "strong", "easy"}
    words = set(str(latest.get("answer") or "").lower().replace(".", "").split()) | {read}
    state = "poor" if words & poor else "good" if words & good else "mixed"
    return state, symptoms, []


_STIMULUS_CACHE = {}


def _stimulus_fingerprint(db, user_id, today):
    conn = db.connect()
    try:
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(day), ''), COALESCE(MAX(checked_at), '') FROM tr_run_speed WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        run_sig = tuple(r) if r else (0, "", "")
    except Exception:
        run_sig = None
    try:
        b = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(day), '') FROM tr_ride_series WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        ride_sig = tuple(b) if b else (0, "")
    except Exception:
        ride_sig = None
    return (id(db), user_id, str(today), run_sig, ride_sig)


def _stimulus_evidence(db, user_id, today):
    cache_key = _stimulus_fingerprint(db, user_id, today)
    cached = _STIMULUS_CACHE.get(cache_key)
    if cached is not None:
        week, evidence, missing = cached
        return dict(week), list(evidence), list(missing)
    try:
        stored = stimulus.stored_history(db, user_id, today=today, windows=(7,))
    except Exception:
        return {}, [], ["stimulus_v1"]
    week = stored["history"]["windows"].get(7, stored["history"]["windows"].get("7", {}))
    measured = any(row.get("sessions", 0) for row in week.values())
    evidence = ([{"source": "stimulus-v1", "kind": "weekly_stimulus", "value": week,
                  "status": "provisional"}] if measured else [])
    missing = [] if measured else ["stimulus_v1"]
    if len(_STIMULUS_CACHE) > 64:
        _STIMULUS_CACHE.clear()
    _STIMULUS_CACHE[cache_key] = (dict(week), list(evidence), list(missing))
    return week, evidence, missing


def build(db, user_id, plan_store, today):
    """Build one weekly recommendation. This function never changes a plan."""
    current = plan_store.week_view(today, today=today)
    previous = [plan_store.week_view(today - timedelta(weeks=n), today=today) for n in range(1, 4)]
    checkins = recovery.recent(db, user_id, limit=1)
    recovery_state, symptoms, missing = _recovery(checkins)
    stimulus_week, stimulus_evidence, stimulus_missing = _stimulus_evidence(db, user_id, today)
    evidence = [{"source": a.get("source"), "kind": "completed_session", "day": day["date"],
                 "title": a.get("title", "Session")} for day in current["days"] for a in day["strava"]
                if str(a.get("source") or "").lower() in guidance.PERMITTED_AI_SOURCES]
    evidence += stimulus_evidence
    if checkins:
        evidence.append({"source": "manual", "kind": "recovery_feedback", "day": checkins[0]["day"]})
    if current["totals"]["miles_planned"]:
        evidence.append({"source": "trainer_plan", "kind": "weekly_plan",
                         "value": current["totals"]["miles_planned"]})
    consistent = 0
    for week in previous:
        target = float(week["totals"]["miles_target"] or 0)
        if target and week["totals"]["miles_run"] >= target * .9:
            consistent += 1
        else:
            break
    today_sessions = [s for day in current["days"] if day["is_today"] for s in day["sessions"]]
    inputs = {
        "mode": "self_coached", "goal": "; ".join(current["week"].get("goals") or []),
        "block_purpose": current["week"].get("review") or "",
        "session_intent": "; ".join(s.get("title") or s.get("kind_label", "") for s in today_sessions),
        "planned_load": current["totals"]["miles_target"], "completed_load": current["totals"]["miles_run"],
        "prior_week_load": previous[0]["totals"]["miles_run"], "consistent_weeks": consistent,
        "recovery": recovery_state, "symptoms": symptoms, "interrupted_days": 0,
        "coach_change_pending": False, "stimulus": stimulus_week, "evidence": evidence,
        "missing": sorted(set(missing + stimulus_missing +
                              ([] if current["totals"]["miles_planned"] else ["planned_sessions"]))),
    }
    return guidance.recommend(inputs)


def current(db, user_id, plan_store, today):
    """Return current guidance and append it once to immutable decision history."""
    recommendation = build(db, user_id, plan_store, today)
    conn = db.connect()
    conn.execute(SCHEMA)
    before = conn.total_changes
    conn.execute("INSERT OR IGNORE INTO tr_guidance_history (user_id, decision_id, recommendation_json) VALUES (?, ?, ?)",
                 (user_id, recommendation["decision_id"], json.dumps(recommendation, sort_keys=True)))
    if conn.total_changes != before:
        db._commit()
    rows = conn.execute("SELECT recommendation_json, created_at FROM tr_guidance_history WHERE user_id = ? "
                        "ORDER BY id DESC LIMIT 5", (user_id,)).fetchall()
    recommendation["history"] = [{**json.loads(row["recommendation_json"]), "created_at": row["created_at"]}
                                 for row in rows]
    return recommendation


def safe_current(db, user_id, plan_store, today):
    """Keep optional guidance failures from taking down Trainer Overview."""
    try:
        return current(db, user_id, plan_store, today)
    except Exception:
        return None


def safe_recovery(db, user_id, limit=3):
    """Return no check-ins when the optional recovery read is unavailable."""
    try:
        return recovery.recent(db, user_id, limit=limit)
    except Exception:
        return []
