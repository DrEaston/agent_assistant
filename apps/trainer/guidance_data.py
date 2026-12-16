"""Trainer V2 guidance from stored data (Studio #251, phase "guidance").

Read-only: it reads this week's plan, completed runs and recovery check-ins, runs the deterministic engine in
guidance.py, and keeps a history of what was suggested. It never edits a plan; accepting a change is a later phase.
Load here is miles, a plain and provisional measure; stimulus-v1 minutes are shown beside it, not mixed into it.
"""

import json
import time
from datetime import date, timedelta

from . import clock, guidance, injuries, plan, recovery, source_policy

LOOKBACK_WEEKS = 6
READ_TO_RECOVERY = {"fresh": "good", "a bit tired": "mixed", "sore": "poor", "hurting": "poor"}
RECOVERY_FRESH_DAYS = 7
SOURCE_LABEL = {"dieter": "manual", "zepp": "fit"}

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_guidance_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    decision_id TEXT NOT NULL,
    week_start TEXT NOT NULL,
    decision TEXT NOT NULL,
    confidence TEXT DEFAULT '',
    version TEXT DEFAULT '',
    payload_json TEXT DEFAULT '{}',
    created_at REAL,
    UNIQUE (user_id, decision_id)
)"""


def ensure(db):
    conn = db.connect()
    if not getattr(db, "_guidance_ready", False):
        conn.execute(SCHEMA)
        db._commit()
        db._guidance_ready = True
    return conn


def _run_rows(view):
    return [a for d in view["days"] for a in d["strava"] if a["is_run"]]


def _recovery_state(db, user_id, today):
    rows = recovery.recent(db, user_id, limit=3)
    for row in rows:
        if (today - date.fromisoformat(row["day"])).days <= RECOVERY_FRESH_DAYS:
            return READ_TO_RECOVERY.get(row["read"], "unknown"), row
    return "unknown", None


def build_inputs(db, user_id, today=None, store=None, coached=False):
    """Plain inputs for guidance.recommend, from stored data only (no network, nothing saved)."""
    today = today or clock.today()
    store = store or plan.PlanStore(db)
    start = plan.week_start(today)
    this = store.week_view(start, today=today)
    prior = [store.week_view(start - timedelta(weeks=n), today=today) for n in range(1, LOOKBACK_WEEKS + 1)]

    prior_miles = prior[0]["totals"]["miles_run"]
    consistent = 0
    for view in prior:
        t = view["totals"]
        target = t["miles_planned"] or t["miles_target"] or 0
        if t["miles_run"] > 0 and t["miles_run"] >= 0.8 * target:
            consistent += 1
        else:
            break

    last_run = None
    for view in [this] + prior:
        for d in view["days"]:
            if d["date"] <= today.isoformat() and any(a["is_run"] for a in d["strava"]):
                last_run = max(last_run or d["date"], d["date"])
    # No run at all in the look-back is missing data, not a break in training.
    interrupted = (today - date.fromisoformat(last_run)).days if last_run else 0

    # Completed work so far is compared with the part of the plan that was due by today.
    due = sum(s["miles"] or 0 for d in this["days"] if d["date"] <= today.isoformat()
              for s in d["sessions"] if s["is_run"])
    planned_week = this["totals"]["miles_planned"] or this["totals"]["miles_target"] or 0
    completed = this["totals"]["miles_run"]

    # Mid-week, completed miles are compared with what was due by today, then scaled to the week's plan.
    on_track = planned_week * min(completed / due, 1.5) if due else planned_week

    missing = []
    if not this["totals"]["miles_planned"]:
        missing.append("planned_sessions")
    if not prior_miles:
        missing.append("prior_week_history")
    if not last_run:
        missing.append("recent_runs")
    recovery_state, answer = _recovery_state(db, user_id, today)
    if recovery_state == "unknown":
        missing.append("recovery_feedback")

    symptoms = []
    if recovery.has_active_injury(db, user_id, today):
        symptoms.append("An injury episode is open or a symptom was reported in the last two weeks.")

    by_source = {}
    for a in _run_rows(this) + [a for v in prior[:1] for a in _run_rows(v)]:
        source = str(a.get("source") or "unknown").lower()
        by_source[source] = by_source.get(source, 0) + 1
    evidence = [{"source": SOURCE_LABEL.get(s, s), "measure": "run_miles", "activities": n,
                 "validated": False, "provisional": True,
                 "ai_allowed": source_policy.allows(s, "ai")} for s, n in sorted(by_source.items())]
    if answer and any(e["ai_allowed"] for e in evidence):  # a check-in alone never supports a step up
        evidence.append({"source": "manual", "measure": "recovery_check_in", "day": answer["day"],
                         "read": answer["read"], "validated": False})

    return {"mode": "coached" if coached else "self_coached",
            "week_start": start.isoformat(),
            "goal": "Consistent aerobic training",
            "block_purpose": "Repeat the usual week; add load only when it is consistent",
            "session_intent": "Keep familiar sessions",
            "planned_load": round(planned_week, 1), "due_so_far": round(due, 1),
            "completed_load": round(on_track, 1),
            "prior_week_load": round(prior_miles, 1), "consistent_weeks": consistent,
            "recovery": recovery_state, "symptoms": symptoms,
            "interrupted_days": interrupted if interrupted >= 4 else 0,
            "evidence": evidence, "missing": missing}


def current(db, user_id, today=None, store=None, coached=False):
    """The guidance for this week, with the numbers it used. Pure read."""
    inputs = build_inputs(db, user_id, today=today, store=store, coached=coached)
    result = guidance.recommend(inputs)
    result["inputs"] = {k: inputs[k] for k in ("planned_load", "due_so_far", "completed_load", "prior_week_load",
                                               "consistent_weeks", "recovery", "interrupted_days")}
    result["week_start"] = inputs["week_start"]
    result["unit"] = "miles (provisional)"
    return result


def record(db, user_id, result):
    """Add this recommendation to his decision history once (the same decision is never saved twice)."""
    conn = ensure(db)
    row = conn.execute("SELECT 1 FROM tr_guidance_decisions WHERE user_id = ? AND decision_id = ?",
                       (user_id, result["decision_id"])).fetchone()
    if row:
        return False
    conn.execute("INSERT INTO tr_guidance_decisions (user_id, decision_id, week_start, decision, confidence, version, "
                 "payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (user_id, result["decision_id"], result["week_start"], result["decision"], result["confidence"],
                  result["version"], json.dumps(result, default=str), time.time()))
    db._commit()
    return True


def history(db, user_id, limit=8):
    rows = ensure(db).execute("SELECT * FROM tr_guidance_decisions WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                              (user_id, limit)).fetchall()
    out = []
    for r in rows:
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        out.append({"decision_id": r["decision_id"], "week_start": r["week_start"], "decision": r["decision"],
                    "confidence": r["confidence"], "version": r["version"],
                    "reasons": payload.get("reasons", []), "day": time.strftime("%b %d", time.localtime(r["created_at"] or 0))})
    return out
