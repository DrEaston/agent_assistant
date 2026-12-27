"""Deterministic, conservative multiweek plan drafts for Trainer V2."""

import hashlib
import json
from datetime import date, timedelta

from . import coaching, plan

VERSION = "multiweek-v3"
BLOCKS = ("automatic", "base", "threshold", "speed", "race")
MODES = ("self_coached", "coached")
PROFILES = ("800_mile", "5k_10k", "half_marathon", "marathon", "general")
READINESS = ("fresh", "tired", "improving_niggle", "pain_flare")
PERMITTED_SOURCES = ("coros", "fit", "manual", "stimulus-v1")
RECOVERY_WORDS = ("pain", "sore", "injury", "injured", "sick", "ill", "exhausted", "fatigue")


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def pain_rating(value):
    if value in (None, ""):
        return None
    try:
        rating = float(value)
    except (TypeError, ValueError):
        raise Invalid("Pain is a number from 0 to 10 in half steps.") from None
    if not 0 <= rating <= 10 or rating * 2 != int(rating * 2):
        raise Invalid("Pain is a number from 0 to 10 in half steps.")
    return rating


def periodization(start, race_date=""):
    race = date.fromisoformat(race_date) if race_date else None
    weeks = max(0, (race - start).days // 7) if race else None
    if weeks == 0 and race:
        return "taper", weeks
    if weeks is not None and weeks <= 5:
        return "race_specific", weeks
    if weeks is not None and weeks <= 10:
        return "sub_threshold", weeks
    return "rebuild_base", weeks


def training_intent(profile, phase, block="automatic"):
    """Describe and weight a mixed-stimulus phase; an override changes emphasis, not exclusivity."""
    automatic = {
        "rebuild_base": ("Aerobic and threshold development with speed maintenance", 1.0, .55),
        "sub_threshold": ("Threshold emphasis with aerobic support and speed maintenance", 1.0, .7),
        "race_specific": ("Event-specific emphasis with threshold and speed support", .8, 1.0),
        "taper": ("Reduced load with familiar threshold and speed signals", .6, .6),
    }
    label, threshold_weight, speed_weight = automatic.get(phase, automatic["rebuild_base"])
    if profile == "800_mile":
        speed_weight = min(1.0, speed_weight + .15)
    elif profile in ("half_marathon", "marathon"):
        threshold_weight, speed_weight = min(1.0, threshold_weight + .1), max(.35, speed_weight - .15)
    overrides = {
        "base": ("Aerobic base emphasis with threshold and speed maintenance", .8, .45),
        "threshold": ("Threshold emphasis with complementary speed maintenance", 1.0, .5),
        "speed": ("Speed emphasis with complementary aerobic and threshold work", .65, 1.0),
        "race": ("Event-specific emphasis with complementary threshold and speed work", .8, 1.0),
    }
    if block in overrides:
        label, threshold_weight, speed_weight = overrides[block]
    why = (f"{label}. The balance is inferred from the athlete profile and "
           f"{'race timing' if phase != 'rebuild_base' else 'current phase'}; safety and recovery still take priority.")
    return {"emphasis": block if block != "automatic" else phase, "label": label, "explanation": why,
            "threshold_weight": threshold_weight, "speed_weight": speed_weight}


def _workouts(profile, phase, threshold_pace, athlete_profile="balanced", prerequisites=None, **loads):
    prerequisites = prerequisites or {}
    return coaching.stimulus_slots(
        profile, athlete_profile, phase, threshold_pace,
        advanced=bool(prerequisites.get("advanced_history")),
        controlled=bool(prerequisites.get("reliable_control")),
        double_threshold_selected=bool(prerequisites.get("double_threshold_selected")),
        **loads,
    )["workouts"]


def _prescription(workout, total_miles):
    """Turn methodology output into calendar-ready instructions without inventing load."""
    dose = workout.get("dose") or {}
    details = str(workout.get("details") or "").strip()
    if dose.get("reps") and dose.get("metres"):
        main = f"Main set: {dose['reps']} x {dose['metres']} m."
    elif dose.get("minutes"):
        reps = 3
        minutes = max(1, round(float(dose["minutes"]) / reps))
        main = f"Main set: {reps} x {minutes} min with 2 min easy jog recovery."
    elif dose.get("metres"):
        reps = 6
        metres = max(20, round(float(dose["metres"]) / reps / 10) * 10)
        main = f"Main set: {reps} x {metres} m with full walk/jog recovery."
    else:
        main = "Main set: easy conversational running only."
    purpose = workout.get("intent") or "the planned training stimulus"
    return (f"Purpose: {purpose}. Warm up 10-15 min easy with drills; {main} {details} "
            f"Cool down easy. Planned total: {float(total_miles or 0):g} mi.")[:500]


def schedule_workouts(sessions, workouts):
    """Put canonical prescriptions into the sessions that acceptance persists."""
    sessions = [dict(item) for item in sessions]
    candidates = [w for w in workouts if w.get("title") != "Easy aerobic familiarization"]
    primary = next((w for w in candidates if "progression" in w.get("title", "").lower()),
                   candidates[0] if candidates else (workouts[0] if workouts else None))
    workout_session = next((s for s in sessions if s.get("kind") == "workout"), None)
    if workout_session and primary:
        workout_session["title"] = primary["title"]
        workout_session["details"] = _prescription(primary, workout_session.get("miles"))
    secondary = next((w for w in candidates if w is not primary and
                      ("speed" in w.get("title", "").lower() or "neuromuscular" in w.get("title", "").lower())), None)
    easy_session = next((s for s in sessions if s.get("kind") == "easy" and s.get("strides")), None)
    if secondary and easy_session:
        easy_session["title"] = f"Easy run + {secondary['title'].lower()}"
        easy_session["details"] = _prescription(secondary, easy_session.get("miles"))
    return sessions


def adjust_week(week, readiness="fresh", pain=None, swap_impact=False):
    if readiness not in READINESS:
        raise Invalid("Choose a listed readiness state.")
    pain = pain_rating(pain)
    factor = {"fresh": 1.0, "tired": .9, "improving_niggle": .8, "pain_flare": .5}[readiness]
    if pain is not None and pain >= 4:
        factor, readiness = min(factor, .5), "pain_flare"
    adjusted = dict(week)
    for key in ("target_miles", "threshold_minutes", "speed_points", "near_sprint_metres"):
        adjusted[key] = round(float(week.get(key, 0)) * factor, 1)
    adjusted["readiness"], adjusted["pain_rating"], adjusted["swap_impact"] = readiness, pain, bool(swap_impact)
    adjusted["workouts"] = list(week.get("workouts", []))
    if readiness == "pain_flare":
        adjusted["threshold_minutes"] = adjusted["speed_points"] = adjusted["near_sprint_metres"] = 0
        adjusted["workouts"] = [{"title": "Recovery / professional review", "details": "No fast running while pain is flaring."}]
        adjusted["sessions"] = [{**s, "kind": "easy", "title": "Recovery / professional review",
                                 "details": "No fast running while pain is flaring; use symptom-free easy work or rest."}
                                if s.get("kind") == "workout" else s for s in adjusted.get("sessions", [])]
    if swap_impact:
        adjusted["workouts"] = [{**w, "details": "Bike/cross-train instead of impact. " + w["details"]} for w in adjusted["workouts"]]
    return adjusted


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
          block="automatic", mode="self_coached", constraints="", weeks=4, settings=None, profile="general",
          trailing_4=None, trailing_12=None, threshold_minutes=0, speed_points=0, safe_speed_limit=0,
          near_sprint_limit=0, threshold_pace="", injury_trend="", sources=PERMITTED_SOURCES,
          athlete_profile="balanced", prerequisites=None):
    """Return a versioned draft. It never writes to the athlete's plan."""
    try:
        start = plan.week_start(start)
        baseline = max(0.0, min(float(baseline_miles), 200.0))
        minutes = max(20, min(int(minutes_per_day), 240))
        weeks = max(2, min(int(weeks), 4))
        race = date.fromisoformat(race_date) if race_date else None
    except (TypeError, ValueError):
        raise Invalid("Use valid dates and training amounts.") from None
    if not str(goal).strip():
        raise Invalid("Add a goal for this block.")
    if block not in BLOCKS or mode not in MODES or profile not in PROFILES:
        raise Invalid("Choose a listed block and coaching mode.")
    if any(source not in PERMITTED_SOURCES for source in sources):
        raise Invalid("Planning may use only COROS, FIT, manual and stimulus-v1 evidence; Strava is excluded.")
    days = _days(available_days)
    if race and race < start:
        raise Invalid("The race date must be after the plan starts.")

    notes = []
    constraint_text = " ".join(str(constraints).split())[:300]
    conservative = any(word in constraint_text.lower() for word in ("injury", "pain", "sick", "ill", "return")) or injury_trend in ("new", "worsening", "active")
    anchors = [float(v) for v in (trailing_4, trailing_12, baseline) if v not in (None, "")]
    baseline = min(anchors) if conservative and anchors else (anchors[0] if anchors else baseline)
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
        phase, weeks_to_race = periodization(week_start, race_date)
        intent = training_intent(profile, phase, block)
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
        threshold_target = round(max(0, float(threshold_minutes)) / 6 * intent["threshold_weight"], 1)
        speed_target = ((min(max(0, float(speed_points)), max(0, float(safe_speed_limit)))
                         if safe_speed_limit else 0) * intent["speed_weight"])
        sprint_target = max(0, float(near_sprint_limit)) * .8 * intent["speed_weight"]
        if conservative:
            threshold_target = speed_target = sprint_target = 0
        workouts = _workouts(profile, phase, threshold_pace, athlete_profile, prerequisites,
                             threshold_minutes=threshold_target, speed_points=speed_target,
                             near_sprint_metres=sprint_target, week_index=index,
                             conservative=conservative)
        if conservative:
            load_reason = "Held at the recent baseline because symptoms or return-to-training constraints take priority; progress only after symptoms improve and the current work is tolerated."
        elif index == 0:
            load_reason = "Starts from permitted recent history; no automatic jump to the usual target."
        elif target > prior:
            load_reason = "Progresses one conservative step after the prior planned week; repeat or reduce it if recovery worsens."
        else:
            load_reason = "Holds the prior target because the history-based progression ceiling has been reached."
        sessions = schedule_workouts(sessions, workouts)
        result.append({"start": week_start.isoformat(), "target_miles": target, "sessions": sessions,
                       "phase": phase, "weeks_to_race": weeks_to_race, "baseline_4": trailing_4,
                       "baseline_12": trailing_12, "threshold_minutes": threshold_target,
                       "speed_points": round(speed_target, 1), "near_sprint_metres": round(sprint_target, 1),
                       "workouts": workouts, "load_reason": load_reason, "training_intent": intent,
                       "methodology_version": coaching.VERSION})
        prior = target
    return {"version": VERSION, "goal": str(goal).strip()[:160], "race_date": race.isoformat() if race else "",
            "block": block, "mode": mode, "profile": profile, "available_days": list(days), "minutes_per_day": minutes,
            "constraints": constraint_text, "weeks": result, "notes": notes,
            "sources": list(sources), "athlete_profile": athlete_profile,
            "requires_approval": True, "can_accept": mode == "self_coached", "automatic_plan_change": False}


def history_anchors(db, user_id, start, races=None):
    """Planner inputs from permitted stored evidence only (never Strava rows)."""
    from . import injuries, source_policy, speed, stimulus
    start = plan.week_start(start)
    filtered = source_policy.filtered_db(db, user_id, "ai")
    conn = filtered.connect()
    clause, sources = source_policy.sql_filter("ai")
    rows = conn.execute(
        f"SELECT started_at,distance_meters,workout_category FROM trainer_imported_workouts "
        f"WHERE user_id=? AND started_at>=? AND started_at<? AND {clause}",
        (user_id, (start - timedelta(weeks=12)).isoformat(), start.isoformat(), *sources)).fetchall()
    def miles(weeks):
        first = start - timedelta(weeks=weeks)
        return round(sum(float(r["distance_meters"] or 0) for r in rows
                         if str(r["started_at"])[:10] >= first.isoformat()
                         and str(r["workout_category"] or "").startswith("run")) / 1609.344 / weeks, 1)
    speed_week = speed.weekly(filtered, user_id, [start], races=races).get(start, {})
    stim = stimulus.stored_history(filtered, user_id, today=start - timedelta(days=1), races=races,
                                   windows=(42,))["history"]["windows"][42]
    run_stim = stim.get("run", {})
    injury_rows = injuries.history(db, user_id).get("observations", [])
    active = [r for r in injury_rows if r.get("trend") not in ("resolved", "unknown")]
    trend = active[-1].get("trend", "") if active else ""
    return {"trailing_4": miles(4), "trailing_12": miles(12),
            "threshold_minutes": run_stim.get("threshold_minutes") or 0,
            "speed_points": speed_week.get("speed_work") or 0,
            "safe_speed_limit": speed_week.get("work_line") or 0,
            "near_sprint_limit": speed_week.get("top_line") or 0,
            "threshold_pace": speed_week.get("cs_pace") or "",
            "injury_trend": trend, "sources": list(PERMITTED_SOURCES)}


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


def accept(draft_plan, store):
    """Persist an approved draft atomically in intent: preflight every week before writing."""
    if not draft_plan.get("can_accept"):
        raise Invalid("A coach-supported draft needs coach review before acceptance.")
    for week in draft_plan.get("weeks", []):
        if store.sessions(week["start"]):
            raise Conflict("One of those weeks already has a plan. Nothing was changed.")
    for week in draft_plan["weeks"]:
        store.save_week(week["start"], miles_target=week["target_miles"], goals=[draft_plan["goal"]])
        for session in week["sessions"]:
            store.add_session(session["day"], session["kind"], session["title"], session.get("miles"),
                              session.get("slot", ""), session.get("details", ""), session.get("strides", 0))


DECISION_SCHEMA = """CREATE TABLE IF NOT EXISTS tr_multiweek_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    draft_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL,
    conflicts_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)"""

REVIEW_SCHEMA = """CREATE TABLE IF NOT EXISTS tr_multiweek_review_access (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, draft_id TEXT NOT NULL,
 coach_id INTEGER NOT NULL, coach_label TEXT NOT NULL, draft_json TEXT NOT NULL DEFAULT '', revoked_at TEXT DEFAULT '',
 UNIQUE(user_id, draft_id, coach_id));
CREATE TABLE IF NOT EXISTS tr_multiweek_reviews (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, draft_id TEXT NOT NULL,
 coach_id INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""


def _review_conn(db):
    def migrate(conn):
        have = {row[1] for row in conn.execute("PRAGMA table_info(tr_multiweek_review_access)")}
        if "draft_json" not in have:
            conn.execute("ALTER TABLE tr_multiweek_review_access ADD COLUMN draft_json TEXT NOT NULL DEFAULT ''")
    if hasattr(db, "run_schema_once"):
        return db.run_schema_once("trainer_multiweek_review", REVIEW_SCHEMA, migrate)
    conn = db.connect()
    conn.executescript(REVIEW_SCHEMA)
    migrate(conn)
    return conn


def grant_review(db, user_id, draft_plan, coach_id, coach_label):
    if draft_plan.get("mode") != "self_coached" or int(coach_id) == int(user_id):
        raise Invalid("Review access is for a separate coach on a self-coached block.")
    conn = _review_conn(db)
    conn.execute("INSERT INTO tr_multiweek_review_access (user_id,draft_id,coach_id,coach_label,draft_json) VALUES (?,?,?,?,?) "
                 "ON CONFLICT(user_id,draft_id,coach_id) DO UPDATE SET coach_label=excluded.coach_label,draft_json=excluded.draft_json,revoked_at=''",
                 (user_id, draft_id(draft_plan), int(coach_id), str(coach_label).strip()[:80], serialize(draft_plan)))
    db._commit()


def revoke_review(db, user_id, draft_plan, coach_id):
    conn = _review_conn(db)
    conn.execute("UPDATE tr_multiweek_review_access SET revoked_at=CURRENT_TIMESTAMP WHERE user_id=? AND draft_id=? AND coach_id=?",
                 (user_id, draft_id(draft_plan), int(coach_id))); db._commit()


def add_review(db, user_id, draft_plan, coach_id, status, note):
    if status not in ("approved", "suggested_edits"):
        raise Invalid("A review is Approved or Suggested edits.")
    conn = _review_conn(db)
    access = conn.execute("SELECT 1 FROM tr_multiweek_review_access WHERE user_id=? AND draft_id=? AND coach_id=? AND revoked_at=''",
                          (user_id, draft_id(draft_plan), int(coach_id))).fetchone()
    if not access:
        raise Invalid("That coach's review access is not active.")
    conn.execute("INSERT INTO tr_multiweek_reviews (user_id,draft_id,coach_id,status,note) VALUES (?,?,?,?,?)",
                 (user_id, draft_id(draft_plan), int(coach_id), status, str(note).strip()[:1000])); db._commit()


def review_thread(db, user_id, draft_plan, coach_id):
    conn = _review_conn(db)
    access = conn.execute("SELECT coach_label,revoked_at FROM tr_multiweek_review_access WHERE user_id=? AND draft_id=? AND coach_id=?",
                          (user_id, draft_id(draft_plan), int(coach_id))).fetchone()
    if not access or access["revoked_at"]:
        raise Invalid("That coach's review access is not active.")
    rows = conn.execute("SELECT status,note,created_at FROM tr_multiweek_reviews WHERE user_id=? AND draft_id=? AND coach_id=? ORDER BY id",
                        (user_id, draft_id(draft_plan), int(coach_id))).fetchall()
    return {"coach_label": access["coach_label"], "reviews": [dict(row) for row in rows]}


def active_reviews(db, user_id, coach_id=None):
    conn = _review_conn(db)
    sql = "SELECT * FROM tr_multiweek_review_access WHERE user_id=? AND revoked_at=''"
    params = [user_id]
    if coach_id is not None:
        sql += " AND coach_id=?"; params.append(int(coach_id))
    rows = conn.execute(sql + " ORDER BY id DESC", params).fetchall()
    return [dict(row) for row in rows]


def review_cards(db, user_id, coach_id):
    cards = []
    for access in active_reviews(db, user_id, coach_id):
        try:
            draft_plan = deserialize(access.get("draft_json"))
        except Invalid:
            continue
        cards.append({"access": access, "draft": draft_plan,
                      "thread": review_thread(db, user_id, draft_plan, coach_id)})
    return cards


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
