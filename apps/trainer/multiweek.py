"""Deterministic, conservative multiweek plan drafts for Trainer V2."""

import hashlib
import json
from datetime import date, timedelta

from . import plan

VERSION = "multiweek-v1"
BLOCKS = ("base", "threshold", "speed", "race")
MODES = ("self_coached", "coached")
RECOVERY_WORDS = ("pain", "sore", "injury", "injured", "sick", "ill", "exhausted", "fatigue")


class Invalid(ValueError):
    pass


def weekly_adaptation(*, completed_miles, planned_miles, current_target, review="", key_completed=False):
    """Suggest next week's target; saving the check-in is the athlete's approval step."""
    try:
        completed = max(0.0, float(completed_miles or 0))
        planned = max(0.0, float(planned_miles or 0))
        target = max(0.0, min(float(current_target or 0), 200.0))
    except (TypeError, ValueError):
        raise Invalid("Weekly totals need to be valid training amounts.") from None
    text = " ".join(str(review or "").split()).lower()
    recovery_concern = any(word in text for word in RECOVERY_WORDS)
    completion = completed / planned if planned else None
    decision, suggested = "maintain", target
    reason = "Keep the target steady while the evidence is incomplete."
    if recovery_concern:
        decision, suggested = "reduce", target * 0.90
        reason = "Your recovery note suggests backing off; review pain or illness with a professional when appropriate."
    elif completion is not None and completion < 0.75:
        decision, suggested = "reduce", target * 0.90
        reason = "Less than three quarters of the planned mileage was completed, so the conservative option is a smaller week."
    elif completion is not None and completion >= 0.90 and key_completed:
        decision, suggested = "progress", target * 1.05
        reason = "At least 90% of the mileage and the key workout were completed; progression is capped at 5%."
    elif completion is not None:
        reason = "Keep the target steady until both mileage and the key workout show consistent completion."
    return {"version": VERSION, "decision": decision, "current_target": round(target, 1),
            "suggested_target": round(suggested * 2) / 2, "reason": reason,
            "requires_approval": True, "completion": round(completion, 2) if completion is not None else None}


def _days(value):
    if isinstance(value, str):
        value = value.split(",")
    days = tuple(d for d in plan.DAYS if d in set(value or ()))
    if len(days) < 3:
        raise Invalid("Choose at least three available training days.")
    return days


def draft(*, start, goal, race_date="", baseline_miles=0, available_days=(), minutes_per_day=60,
          block="base", mode="self_coached", constraints="", weeks=4, settings=None):
    """Return a versioned draft. It never writes to the athlete's plan."""
    try:
        start = plan.week_start(start)
        baseline = max(0.0, min(float(baseline_miles), 200.0))
        minutes = max(20, min(int(minutes_per_day), 240))
        weeks = max(2, min(int(weeks), 8))
        race = date.fromisoformat(race_date) if race_date else None
    except (TypeError, ValueError):
        raise Invalid("Use valid dates and training amounts.") from None
    if not str(goal).strip():
        raise Invalid("Add a goal for this block.")
    if block not in BLOCKS or mode not in MODES:
        raise Invalid("Choose a listed block and coaching mode.")
    days = _days(available_days)
    if race and race < start:
        raise Invalid("The race date must be after the plan starts.")

    notes = []
    constraint_text = " ".join(str(constraints).split())[:300]
    conservative = any(word in constraint_text.lower() for word in ("injury", "pain", "sick", "ill", "return"))
    if conservative:
        notes.append("A health or return-to-training constraint keeps every week at or below the recent baseline; seek professional review when appropriate.")
    if baseline <= 0:
        notes.append("No usable recent workload was supplied, so the draft starts conservatively and does not progress.")
    if mode == "coached":
        notes.append("This is a suggestion beside the coach's plan. It cannot be accepted here or replace coach sessions.")

    usual = dict(plan.DEFAULTS, **(settings or {}))
    usual["rest_day"] = next((d for d in plan.DAYS if d not in days), "")
    result = []
    prior = baseline or min(20.0, len(days) * 3.0)
    for index in range(weeks):
        week_start = start + timedelta(weeks=index)
        target = prior if index == 0 else min(prior * 1.05, baseline * 1.10 if baseline else prior)
        if conservative or baseline <= 0:
            target = min(target, baseline) if baseline else prior
        if race and week_start <= race <= week_start + timedelta(days=6):
            target *= 0.70
        target = round(target * 2) / 2
        week_settings = dict(usual, miles=target)
        sessions = [s for s in plan.draft_week(week_settings, week_start)
                    if plan.DAYS[date.fromisoformat(s["day"]).weekday()] in days]
        for session in sessions:
            if session["kind"] in plan.RUN_KINDS and session.get("miles"):
                session["miles"] = min(session["miles"], round(minutes / 10, 1))
            session["details"] = (session.get("details") or "Familiar effort; adjust down if recovery is poor.")
        result.append({"start": week_start.isoformat(), "target_miles": target, "sessions": sessions})
        prior = target
    return {"version": VERSION, "goal": str(goal).strip()[:160], "race_date": race.isoformat() if race else "",
            "block": block, "mode": mode, "available_days": list(days), "minutes_per_day": minutes,
            "constraints": constraint_text, "weeks": result, "notes": notes,
            "requires_approval": True, "can_accept": mode == "self_coached"}


def serialize(draft_plan):
    return json.dumps(draft_plan, separators=(",", ":"), sort_keys=True)


def deserialize(value):
    try:
        result = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise Invalid("That draft could not be read. Generate it again.") from None
    if result.get("version") != VERSION or not result.get("requires_approval"):
        raise Invalid("That is not a current Trainer draft.")
    return result


DECISION_SCHEMA = """CREATE TABLE IF NOT EXISTS tr_multiweek_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    draft_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL,
    conflicts_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)"""


def draft_id(draft_plan):
    return hashlib.sha256(serialize(draft_plan).encode("utf-8")).hexdigest()[:20]


def conflicts(draft_plan, plan_store):
    found = []
    for week in draft_plan.get("weeks", []):
        start = week.get("start", "")
        sessions = plan_store.sessions(start)
        if sessions:
            found.append({"start": start, "sessions": len(sessions)})
    return found


def record_decision(db, user_id, draft_plan, actor, outcome, plan_store):
    """Append a review outcome without changing either the draft or current plan."""
    if draft_plan.get("mode") != "coached":
        raise Invalid("Only coach-supported drafts use review decisions.")
    if actor not in ("athlete", "coach") or outcome not in ("accept", "decline"):
        raise Invalid("Choose accept or decline as the athlete or coach.")
    found = conflicts(draft_plan, plan_store)
    conn = db.connect()
    conn.execute(DECISION_SCHEMA)
    conn.execute("INSERT INTO tr_multiweek_decisions (user_id, draft_id, actor, outcome, conflicts_json) VALUES (?, ?, ?, ?, ?)",
                 (user_id, draft_id(draft_plan), actor, outcome, json.dumps(found, sort_keys=True)))
    db._commit()
    return {"actor": actor, "outcome": outcome, "conflicts": found}


def decision_history(db, user_id, draft_plan):
    conn = db.connect()
    conn.execute(DECISION_SCHEMA)
    rows = conn.execute("SELECT actor, outcome, conflicts_json, created_at FROM tr_multiweek_decisions WHERE user_id = ? AND draft_id = ? ORDER BY id",
                        (user_id, draft_id(draft_plan))).fetchall()
    return [{"actor": row["actor"], "outcome": row["outcome"],
             "conflicts": json.loads(row["conflicts_json"]), "created_at": row["created_at"]}
            for row in rows]
