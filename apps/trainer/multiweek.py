"""Deterministic, conservative multiweek and macrocycle plan drafts for Trainer V2."""

import hashlib
import json
from datetime import date, timedelta

from . import coaching, plan

VERSION = "multiweek-v4"
MAX_WEEKS = 24
BLOCKS = ("automatic", "base", "threshold", "speed", "race")
MODES = ("self_coached", "coached")
PROFILES = ("800_mile", "5k_10k", "half_marathon", "marathon", "general")
READINESS = ("fresh", "tired", "improving_niggle", "pain_flare")
PERMITTED_SOURCES = ("coros", "fit", "manual", "stimulus-v1")
RECOVERY_WORDS = ("pain", "sore", "injury", "injured", "sick", "ill", "exhausted", "fatigue")
LONG_RUN_CAPS = {"800_mile": 14.0, "5k_10k": 16.0, "half_marathon": 18.0, "marathon": 22.0, "general": 15.0}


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


def _parse_dates(value):
    if not value:
        return ()
    items = value.replace("\n", ",").split(",") if isinstance(value, str) else list(value)
    out = []
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            out.append(date.fromisoformat(text[:10]))
        except ValueError:
            raise Invalid(f"Use YYYY-MM-DD dates for tune-up races (got {text!r}).") from None
    return tuple(sorted(set(out)))


def _parse_down_weeks(value, start):
    """Parse 1-based week numbers (e.g. '4, 9') or ISO dates into week-start ISO strings."""
    if not value:
        return set()
    items = value.replace("\n", ",").split(",") if isinstance(value, str) else list(value)
    out = set()
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.isdigit():
            wk = int(text)
            if 1 <= wk <= MAX_WEEKS:
                out.add((start + timedelta(weeks=wk - 1)).isoformat())
            else:
                raise Invalid(f"Down week numbers must be between 1 and {MAX_WEEKS}.")
        else:
            try:
                out.add(plan.week_start(text[:10]).isoformat())
            except ValueError:
                raise Invalid(f"Use week numbers or YYYY-MM-DD dates for down weeks (got {text!r}).") from None
    return out


def periodization(start, race_date="", profile="general"):
    race = date.fromisoformat(race_date) if race_date else None
    weeks = max(0, (race - start).days // 7) if race else None
    if weeks is None:
        return "rebuild_base", None
    taper_limit = 2 if profile == "marathon" else 1
    if weeks <= taper_limit:
        return "taper", weeks
    if weeks <= 5:
        return "race_specific", weeks
    if weeks <= (12 if profile == "marathon" else 10):
        return "sub_threshold", weeks
    return "rebuild_base", weeks


def _taper_factor(profile, weeks_to_race):
    if profile == "marathon":
        return {2: 0.85, 1: 0.70, 0: 0.55}.get(weeks_to_race, 0.70)
    if profile == "half_marathon":
        return {1: 0.82, 0: 0.62}.get(weeks_to_race, 0.70)
    return {1: 0.85, 0: 0.65}.get(weeks_to_race, 0.70)


def training_intent(profile, phase, block="automatic", preserve_speed_reserve=False):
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
    if preserve_speed_reserve and phase in ("rebuild_base", "sub_threshold"):
        speed_weight = min(1.0, round(speed_weight + .15, 2))
    overrides = {
        "base": ("Aerobic base emphasis with threshold and speed maintenance", .8, .45),
        "threshold": ("Threshold emphasis with complementary speed maintenance", 1.0, .5),
        "speed": ("Speed emphasis with complementary aerobic and threshold work", .65, 1.0),
        "race": ("Event-specific emphasis with complementary threshold and speed work", .8, 1.0),
    }
    if block in overrides:
        label, threshold_weight, speed_weight = overrides[block]
        if preserve_speed_reserve and block in ("base", "threshold"):
            speed_weight = min(1.0, round(speed_weight + .15, 2))
    speed_note = " Speed reserve is elevated for transitioning to shorter races after this block." if preserve_speed_reserve else ""
    why = (f"{label}. The balance is inferred from the athlete profile and "
           f"{'race timing' if phase != 'rebuild_base' else 'current phase'}; safety and recovery still take priority.{speed_note}")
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
        total_min = float(dose["minutes"])
        style = dose.get("rep_style") or "cruise_3"
        if style == "cruise_short" and total_min >= 15:
            reps = 5 if total_min >= 20 else 4
            minutes = max(2, round(total_min / reps))
            main = f"Main set: {reps} x {minutes} min with 90 s easy jog recovery."
        elif style == "tempo_blocks" and total_min >= 16:
            reps = 2
            minutes = max(6, round(total_min / reps))
            main = f"Main set: {reps} x {minutes} min with 3 min easy jog recovery."
        else:
            reps = 3
            minutes = max(1, round(total_min / reps))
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


def _long_run_details(profile, phase, is_deload):
    if is_deload or phase == "taper":
        return "Relaxed aerobic long run; keep effort easy to absorb recent work."
    if phase == "race_specific":
        if profile == "marathon":
            return "Easy aerobic start; include 20-40 min steady near marathon demand if recovered. Fuel every 30-40 min."
        if profile == "half_marathon":
            return "Easy aerobic start; finish the final 15-20 min at controlled aerobic strength effort if legs feel good."
        return "Steady aerobic endurance run; keep effort conversational so legs stay fresh for race-specific speed."
    if phase == "sub_threshold":
        return "Aerobic endurance run; optional relaxed steady finish over the last 10-15 min if recovery is good. Fuel if over 75 min."
    return "Easy conversational effort. Fuel and drink on the way if it's over 75 minutes."


def schedule_workouts(sessions, workouts, *, race_date="", tuneup_dates=(), goal="",
                      phase="rebuild_base", is_deload=False, profile="general"):
    """Put canonical prescriptions into the sessions that acceptance persists."""
    sessions = [dict(item) for item in sessions]
    week_days = {s["day"] for s in sessions}
    goal_race_in_week = race_date if race_date and race_date in week_days else ""
    tuneup_in_week = next((d.isoformat() for d in tuneup_dates if d.isoformat() in week_days and d.isoformat() != goal_race_in_week), "")
    race_day_iso = goal_race_in_week or tuneup_in_week

    if race_day_iso:
        race_dt = date.fromisoformat(race_day_iso)
        shakeout_iso = (race_dt - timedelta(days=1)).isoformat()
        is_goal = bool(goal_race_in_week)
        race_title = f"Goal race: {goal}" if is_goal and goal else ("Goal race" if is_goal else "Tune-up race (B-race)")
        race_details = ("Target race day. Warm up thoroughly with light strides, race smart, and cool down easy."
                        if is_goal else
                        "B-race / tune-up effort. Treat as controlled race-rhythm stimulus without digging a deep recovery hole.")
        placed_race = False
        for s in sessions:
            if s["day"] == race_day_iso and s.get("kind") in plan.RUN_KINDS + ("rest",):
                s["kind"] = "race"
                s["title"] = race_title[:120]
                s["details"] = race_details
                s["strides"] = 0
                placed_race = True
            elif s["day"] == shakeout_iso and s.get("kind") in plan.RUN_KINDS:
                s["kind"] = "easy"
                s["title"] = "Pre-race shakeout"
                s["miles"] = min(float(s.get("miles") or 3.0), 3.5)
                s["strides"] = 4
                s["details"] = "Short easy shakeout + 4 x 15 s relaxed strides to stay sharp for tomorrow."
        if not placed_race:
            sessions.append({"day": race_day_iso, "slot": "08:00", "kind": "race", "title": race_title[:120],
                             "miles": None, "details": race_details, "strides": 0})
            sessions.sort(key=lambda x: (x["day"], x.get("slot") or "99", x.get("kind") not in plan.RUN_KINDS))

    candidates = [w for w in workouts if w.get("title") != "Easy aerobic familiarization"]
    primary = next((w for w in candidates if "progression" in w.get("title", "").lower()),
                   candidates[0] if candidates else (workouts[0] if workouts else None))
    speed_workout = next((w for w in candidates if w is not primary and
                          ("speed" in w.get("title", "").lower() or "neuromuscular" in w.get("title", "").lower())), None)
    complementary = next((w for w in candidates if w is not primary and w is not speed_workout), None)

    workout_session = next((s for s in sessions if s.get("kind") == "workout"), None)
    if workout_session and primary:
        if goal_race_in_week:
            workout_session["title"] = f"Race-week tune-up ({primary['title'].lower()})"
            workout_session["details"] = (f"Short race-week sharpener (half normal volume). "
                                          f"{_prescription(primary, workout_session.get('miles'))}")[:500]
        else:
            workout_session["title"] = primary["title"]
            workout_session["details"] = _prescription(primary, workout_session.get("miles"))

    # Schedule complementary quality workout (e.g., threshold maintenance during race-specific weeks)
    # on a well-spaced second quality day so mixed-stimulus work isn't silently dropped from the calendar.
    run_sessions = [s for s in sessions if s.get("kind") in plan.RUN_KINDS]
    if complementary and len(run_sessions) >= 4 and not is_deload and phase != "taper" and not race_day_iso:
        used_days = {date.fromisoformat(s["day"]).weekday()
                     for s in sessions if s.get("kind") in ("workout", "long", "race")}
        easy_candidates = [s for s in sessions if s.get("kind") == "easy"]
        second_slot = next(
            (s for s in easy_candidates
             if all(min(abs(date.fromisoformat(s["day"]).weekday() - u),
                        7 - abs(date.fromisoformat(s["day"]).weekday() - u)) >= 2 for u in used_days)),
            None,
        )
        if second_slot:
            second_slot["kind"] = "workout"
            second_slot["title"] = complementary["title"]
            second_slot["strides"] = 0
            second_slot["details"] = _prescription(complementary, second_slot.get("miles"))

    easy_session = next((s for s in sessions if s.get("kind") == "easy" and s.get("strides")), None)
    if speed_workout and easy_session:
        easy_session["title"] = f"Easy run + {speed_workout['title'].lower()}"
        easy_session["details"] = _prescription(speed_workout, easy_session.get("miles"))

    for s in sessions:
        if s.get("kind") == "long":
            s["details"] = _long_run_details(profile, phase, is_deload)

    return sessions


def apply_bike_offset(sessions, *, run_offset_pct=0, bike_threshold=False, bike_note=""):
    """Return sessions with an explicit cycling tradeoff; completed runs are immutable."""
    try:
        pct = max(0.0, min(float(run_offset_pct or 0), 40.0))
    except (TypeError, ValueError):
        raise Invalid("Bike load offset must be between 0 and 40 percent.") from None
    adjusted = [dict(session) for session in sessions]
    note = " ".join(str(bike_note or "").split())[:160]
    suffix = f" Bike load offset: -{pct:g}% remaining run volume."
    if note:
        suffix += f" {note}."
    for session in adjusted:
        if session.get("status") == "done":
            continue
        if pct and session.get("kind") in ("easy", "long") and session.get("miles"):
            session["miles"] = max(2.0, round(float(session["miles"]) * (1 - pct / 100) * 2) / 2)
            session["details"] = (str(session.get("details") or "").rstrip() + suffix)[:500]
    if bike_threshold:
        workouts = [s for s in adjusted if s.get("kind") == "workout"]
        secondary = next((s for s in workouts[1:] if s.get("status") != "done"), None)
        if secondary:
            secondary["kind"] = "easy"
            secondary["title"] = "Easy run + strides (bike threshold replacement)"
            secondary["strides"] = max(int(secondary.get("strides") or 0), 4)
            secondary["details"] = ((str(secondary.get("details") or "").rstrip() +
                                     " Bike threshold replaces this secondary run workout; primary run quality stays.")[:500])
    return adjusted


def adjust_week(week, readiness="fresh", pain=None, swap_impact=False,
                run_offset_pct=0, bike_threshold=False, bike_note=""):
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
    adjusted["sessions"] = apply_bike_offset(adjusted.get("sessions", []), run_offset_pct=run_offset_pct,
                                               bike_threshold=bike_threshold, bike_note=bike_note)
    adjusted["bike_offset_pct"] = max(0.0, min(float(run_offset_pct or 0), 40.0))
    adjusted["bike_threshold"] = bool(bike_threshold)
    if adjusted.get("sessions"):
        adjusted["target_miles"] = round(sum(float(s.get("miles") or 0) for s in adjusted["sessions"]
                                             if s.get("kind") in plan.RUN_KINDS), 1)
    return adjusted


def weekly_adaptation(*, completed_miles, planned_miles, current_target, review="", key_completed=False,
                      ride_aerobic_minutes=0, ride_threshold_minutes=0):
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
    elif completion is not None and 0.70 <= completion < 0.90 and float(ride_aerobic_minutes or 0) >= 90:
        decision, suggested = "maintain", target
        reason = "Cycling supplied substantial aerobic volume, so hold run-impact progression steady rather than cutting the week."
        if float(ride_threshold_minutes or 0) >= 15:
            reason += " Bike threshold also counts toward this week's threshold budget."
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


def _resolve_weeks(weeks, start, race):
    mode = str(weeks or "").strip().lower()
    if mode == "auto":
        if race:
            span = (plan.week_start(race) - start).days // 7 + 1
            return max(2, min(span, MAX_WEEKS))
        return 4
    if mode == "to_race":
        if not race:
            raise Invalid("Add a race date to plan a full block to race day.")
        span = (plan.week_start(race) - start).days // 7 + 1
        return max(2, min(span, MAX_WEEKS))
    return max(2, min(int(weeks), MAX_WEEKS))


def draft(*, start, goal, race_date="", baseline_miles=0, baseline_override=None,
          available_days=(), minutes_per_day=60,
          long_run_minutes=None, peak_miles=None, tuneup_races=(), down_weeks=(),
          preserve_speed_reserve=False, symptom_status="", injury_summary="",
          ride_aerobic_minutes=0, ride_threshold_minutes=0,
          block="automatic", mode="self_coached", constraints="", weeks=4, settings=None, profile="general",
          trailing_4=None, trailing_12=None, proven_peak=None, threshold_minutes=0, speed_points=0, safe_speed_limit=0,
          near_sprint_limit=0, threshold_pace="", injury_trend="", sources=PERMITTED_SOURCES,
          athlete_profile="balanced", prerequisites=None):
    """Return a versioned macrocycle + weekly schedule draft. It never writes to the athlete's plan."""
    try:
        start = plan.week_start(start)
        baseline = max(0.0, min(float(baseline_miles or 0), 200.0))
        override = (max(0.0, min(float(baseline_override), 200.0))
                    if baseline_override not in (None, "") else None)
        minutes = max(20, min(int(minutes_per_day), 240))
        long_minutes = (max(minutes, min(int(long_run_minutes), 300))
                        if long_run_minutes not in (None, "") else None)
        race = date.fromisoformat(race_date) if race_date else None
        total_weeks = _resolve_weeks(weeks, start, race)
        requested_peak = (max(0.0, min(float(peak_miles), 200.0))
                          if peak_miles not in (None, "") else None)
    except Invalid:
        raise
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
    tuneups = _parse_dates(tuneup_races)
    planned_down = _parse_down_weeks(down_weeks, start)

    notes = []
    constraint_text = " ".join(str(constraints).split())[:300]
    symptom_choice = str(symptom_status or "").strip().lower()
    if symptom_choice == "resolved":
        effective_injury_trend = ""
        notes.append("Marked recent symptom note as resolved; proceeding with normal progression (back off immediately if symptoms return).")
    elif symptom_choice == "mild_manageable":
        effective_injury_trend = "improving"
        notes.append("Mild/manageable niggle selected: progression is slowed (+3%/wk) with slightly reduced intensity; stop fast running if symptoms worsen.")
    else:
        effective_injury_trend = injury_trend

    mild_niggle = symptom_choice == "mild_manageable"
    conservative = (
        any(word in constraint_text.lower() for word in ("injury", "pain", "sick", "ill", "return"))
        or effective_injury_trend in ("new", "worsening", "active")
    )
    history_vals = [float(v) for v in (trailing_4, trailing_12) if v not in (None, "") and float(v) > 0]
    anchors = [float(v) for v in (trailing_4, trailing_12, baseline) if v not in (None, "")]
    if override is not None and override > 0 and not conservative:
        if history_vals:
            max_safe_start = round(max(history_vals) * 1.15 * 2) / 2
            if override > max_safe_start:
                baseline = max_safe_start
                notes.append(f"Requested starting mileage ({override:g} mi) was capped at {baseline:g} mi based on your recent 12-week history.")
            else:
                baseline = override
        else:
            baseline = override
    else:
        baseline = min(anchors) if conservative and anchors else (anchors[0] if anchors else baseline)
    if conservative:
        detail = f" ({injury_summary})" if injury_summary else ""
        notes.append(f"A health or return-to-training constraint{detail} keeps every week at or below the recent baseline; seek professional review when appropriate.")
    if baseline <= 0:
        notes.append("No usable recent workload was supplied, so the draft starts conservatively and does not progress.")
    if mode == "coached":
        notes.append("This is a suggestion beside the coach's plan. It cannot be accepted here or replace coach sessions.")
    if float(ride_aerobic_minutes or 0) >= 120:
        weekly_ride = round(float(ride_aerobic_minutes) / 6.0)
        notes.append(f"Permitted cycling history shows ~{weekly_ride} aerobic ride min/week; run volume still progresses conservatively from run history alone.")
    if total_weeks > 4:
        notes.append(f"Full {total_weeks}-week macrocycle uses 3:1 build/deload mesocycles. Accept the first 4 rolling weeks and re-draft from live COROS/FIT data after each mesocycle, or accept the full block.")

    long_block = total_weeks > 4 or requested_peak is not None or bool(planned_down) or bool(tuneups)
    proven = max(float(proven_peak or 0), float(trailing_12 or 0), baseline)
    if baseline > 0:
        if mild_niggle:
            default_peak = max(baseline * 1.20, proven) if long_block else baseline * 1.06
            safe_peak_cap = max(baseline * 1.45, proven * 1.25)
        else:
            default_peak = min(max(baseline * 1.30, proven * 1.12), proven + 12.0) if long_block else baseline * 1.10
            safe_peak_cap = max(baseline * 1.45, proven * 1.25)
        if requested_peak is not None:
            peak_ceiling = max(baseline, min(requested_peak, safe_peak_cap))
            if requested_peak > safe_peak_cap:
                notes.append(f"Requested peak ({requested_peak:g} mi) was capped conservatively at {peak_ceiling:.1f} mi based on recent baseline.")
        else:
            peak_ceiling = default_peak
    else:
        peak_ceiling = 0.0

    step_mult = 1.03 if mild_niggle else 1.05
    usual = dict(plan.DEFAULTS, **(settings or {}))
    usual["rest_day"] = next((d for d in plan.DAYS if d not in days), "")
    result = []
    macrocycle = []
    prior_build = baseline or min(20.0, len(days) * 3.0)
    prior_target = prior_build
    phase_counts = {}
    time_capped_any = False

    for index in range(total_weeks):
        week_start = start + timedelta(weeks=index)
        week_end = week_start + timedelta(days=6)
        week_iso = week_start.isoformat()
        phase, weeks_to_race = periodization(week_start, race_date, profile=profile)
        phase_week_index = phase_counts.get(phase, 0)
        phase_counts[phase] = phase_week_index + 1
        intent = training_intent(profile, phase, block, preserve_speed_reserve=bool(preserve_speed_reserve))

        is_goal_week = bool(race and week_start <= race <= week_end)
        tuneup_in_week = next((d for d in tuneups if week_start <= d <= week_end and (not race or d != race)), None)
        next_phase, _ = periodization(week_start + timedelta(weeks=1), race_date, profile=profile)
        is_scheduled_deload = long_block and (
            week_iso in planned_down
            or ((index + 1) % 4 == 0 and phase != "taper" and next_phase != "taper" and not is_goal_week)
        )
        is_deload = bool(is_scheduled_deload and not conservative and baseline > 0)

        if conservative or baseline <= 0:
            target = min(prior_build, baseline) if baseline else prior_build
            week_type = "conservative"
        elif phase == "taper" and weeks_to_race is not None:
            taper_mult = _taper_factor(profile, weeks_to_race)
            target = prior_build * taper_mult
            week_type = "race" if is_goal_week else "taper"
        elif is_deload:
            target = prior_build * 0.84
            week_type = "deload"
        elif tuneup_in_week:
            target = prior_build * 0.90
            week_type = "tuneup"
        else:
            if index == 0:
                target = prior_build
            elif phase == "race_specific" and long_block and prior_build >= proven:
                # Stabilize volume during the final race-specific month while speed intensity climbs.
                target = min(prior_build, peak_ceiling)
            else:
                if long_block and proven > baseline and prior_build < proven:
                    step = min(max(prior_build * (.06 if mild_niggle else .10),
                                   1.5 if mild_niggle else 2.5), 2.5 if mild_niggle else 4.0)
                    target = min(prior_build + step, peak_ceiling)
                else:
                    target = min(prior_build * step_mult, peak_ceiling)
            prior_build = target
            week_type = "build"
        if is_goal_week and (conservative or baseline <= 0):
            target *= 0.70
            week_type = "race"

        target = round(target * 2) / 2
        week_settings = dict(usual, miles=target)
        sessions = [s for s in plan.draft_week(week_settings, week_start)
                    if plan.DAYS[date.fromisoformat(s["day"]).weekday()] in days]

        # Scale long run share across longer blocks (deload/taper shorter, peak build slightly longer).
        if long_block:
            long_share = 0.22 if (is_deload or phase == "taper") else (0.27 if phase in ("sub_threshold", "race_specific") else 0.25)
            long_cap = LONG_RUN_CAPS.get(profile, 16.0)
            for s in sessions:
                if s.get("kind") == "long":
                    s["miles"] = min(long_cap, round(target * long_share * 2) / 2)

        for session in sessions:
            if session["kind"] in plan.RUN_KINDS and session.get("miles"):
                cap_min = long_minutes if (session["kind"] == "long" and long_minutes is not None) else minutes
                max_mi = round(cap_min / 10, 1)
                if session["miles"] > max_mi:
                    session["miles"] = max_mi
                    time_capped_any = True
            session["details"] = (session.get("details") or "Familiar effort; adjust down if recovery is poor.")

        niggle_mult = 0.80 if mild_niggle else 1.0
        tuneup_mult = (0.85 if tuneup_in_week else 1.0) * niggle_mult
        speed_deload_mult = (0.75 if is_deload else (0.85 if tuneup_in_week else 1.0)) * niggle_mult
        threshold_target = round(max(0, float(threshold_minutes)) / 6 * intent["threshold_weight"] * tuneup_mult, 1)
        speed_target = ((min(max(0, float(speed_points)), max(0, float(safe_speed_limit)))
                         if safe_speed_limit else 0) * intent["speed_weight"] * speed_deload_mult)
        sprint_target = max(0, float(near_sprint_limit)) * .8 * intent["speed_weight"] * speed_deload_mult
        if conservative:
            threshold_target = speed_target = sprint_target = 0
        workouts = _workouts(profile, phase, threshold_pace, athlete_profile, prerequisites,
                             threshold_minutes=threshold_target, speed_points=speed_target,
                             near_sprint_metres=sprint_target, week_index=index,
                             conservative=conservative, is_deload=is_deload,
                             phase_week_index=phase_week_index)
        scheduled_threshold = next((w["dose"]["minutes"] for w in workouts if (w.get("dose") or {}).get("minutes")), 0)
        display_threshold = round(scheduled_threshold, 1) if (long_block and scheduled_threshold) else threshold_target

        if conservative:
            load_reason = "Held at the recent baseline because symptoms or return-to-training constraints take priority; progress only after symptoms improve and the current work is tolerated."
        elif is_goal_week:
            load_reason = f"Race week taper ({round(_taper_factor(profile, 0) * 100)}% of build volume) to arrive fresh with short, familiar sharpening."
        elif phase == "taper":
            load_reason = f"Progressive pre-taper cutback ({round(_taper_factor(profile, weeks_to_race) * 100)}% of build volume) while retaining familiar intensity."
        elif is_deload:
            load_reason = "Planned deload / absorption week (~84% volume, lighter quality) to consolidate fitness before the next mesocycle."
        elif tuneup_in_week:
            load_reason = f"Tune-up race week ({tuneup_in_week.isoformat()}): ~90% volume with B-race replacing extra midweek load."
        elif index == 0:
            load_reason = "Starts from permitted recent history; no automatic jump to the usual target."
        elif target > prior_target:
            pct = "3%" if mild_niggle else "5%"
            load_reason = f"Progresses one conservative step (+{pct}) inside the current 3:1 mesocycle; repeat or reduce if recovery worsens."
        elif phase == "race_specific" and long_block and prior_build >= proven:
            load_reason = "Holds volume steady near peak while shifting workload into race-specific speed and threshold maintenance."
        else:
            load_reason = "Holds the prior target because the history-based progression ceiling has been reached."

        sessions = schedule_workouts(
            sessions, workouts,
            race_date=race.isoformat() if race else "",
            tuneup_dates=tuneups,
            goal=str(goal).strip()[:160],
            phase=phase,
            is_deload=is_deload,
            profile=profile,
        )
        long_miles = next((s.get("miles") for s in sessions if s.get("kind") == "long"), 0) or 0
        event_note = ("Goal race" if is_goal_week else
                      (f"Tune-up ({tuneup_in_week.isoformat()})" if tuneup_in_week else
                       ("Deload" if is_deload else ("Taper" if phase == "taper" else "Build"))))
        week_entry = {"week_number": index + 1, "start": week_iso, "target_miles": target, "long_run_miles": long_miles,
                      "week_type": week_type, "is_deload": is_deload, "event_note": event_note,
                      "sessions": sessions, "phase": phase, "weeks_to_race": weeks_to_race,
                      "baseline_4": trailing_4, "baseline_12": trailing_12, "proven_peak": proven_peak,
                      "threshold_minutes": display_threshold,
                      "speed_points": round(speed_target, 1), "near_sprint_metres": round(sprint_target, 1),
                      "workouts": workouts, "load_reason": load_reason, "training_intent": intent,
                      "methodology_version": coaching.VERSION}
        result.append(week_entry)
        macrocycle.append({
            "week_number": index + 1, "start": week_iso, "phase": phase, "week_type": week_type,
            "event_note": event_note, "target_miles": target, "long_run_miles": long_miles,
            "threshold_minutes": display_threshold, "speed_points": round(speed_target, 1),
            "near_sprint_metres": round(sprint_target, 1),
        })
        prior_target = target

    if time_capped_any:
        notes.append("One or more runs were trimmed to fit your daily/long-run time limits; increase available minutes if you want full session distances.")

    return {"version": VERSION, "goal": str(goal).strip()[:160], "race_date": race.isoformat() if race else "",
            "block": block, "mode": mode, "profile": profile, "available_days": list(days),
            "minutes_per_day": minutes, "long_run_minutes": long_minutes,
            "peak_miles": round(peak_ceiling, 1) if peak_ceiling else None,
            "tuneup_races": [d.isoformat() for d in tuneups],
            "down_weeks": sorted(planned_down),
            "preserve_speed_reserve": bool(preserve_speed_reserve),
            "constraints": constraint_text, "weeks": result, "macrocycle": macrocycle, "notes": notes,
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
        (user_id, (start - timedelta(weeks=16)).isoformat(), start.isoformat(), *sources)).fetchall()
    def miles(weeks):
        first = start - timedelta(weeks=weeks)
        return round(sum(float(r["distance_meters"] or 0) for r in rows
                         if str(r["started_at"])[:10] >= first.isoformat()
                         and str(r["workout_category"] or "").startswith("run")) / 1609.344 / weeks, 1)
    weekly = []
    for offset in range(16):
        week_start = start - timedelta(weeks=offset + 1)
        week_end = week_start + timedelta(days=7)
        weekly.append(sum(float(r["distance_meters"] or 0) for r in rows
                          if week_start.isoformat() <= str(r["started_at"])[:10] < week_end.isoformat()
                          and str(r["workout_category"] or "").startswith("run")) / 1609.344)
    proven_peak = max((sum(weekly[i:i + 3]) / 3 for i in range(len(weekly) - 2)), default=0)
    speed_week = speed.weekly(filtered, user_id, [start], races=races).get(start, {})
    stim = stimulus.stored_history(filtered, user_id, today=start - timedelta(days=1), races=races,
                                   windows=(42,))["history"]["windows"][42]
    run_stim = stim.get("run", {})
    ride_stim = stim.get("ride", {})
    injury_rows = injuries.history(db, user_id).get("observations", [])
    recent_cutoff = (start - timedelta(days=21)).isoformat()
    active = []
    for r in injury_rows:
        if r.get("trend") in ("resolved", "unknown"):
            continue
        obs_day = str(r.get("observed_start") or r.get("reported_at") or "")[:10]
        if obs_day and obs_day < recent_cutoff:
            continue
        active.append(r)
    latest_injury = active[-1] if active else None
    trend = latest_injury.get("trend", "") if latest_injury else ""
    injury_summary = ""
    if latest_injury:
        when = str(latest_injury.get("observed_start") or latest_injury.get("reported_at") or "")[:10]
        loc = " ".join(x for x in (latest_injury.get("laterality"), latest_injury.get("body_location"),
                                   latest_injury.get("symptom")) if x and x != "unknown")
        excerpt = " ".join(str(latest_injury.get("original_text") or "").split())[:90]
        injury_summary = f"{when}: {loc or 'symptom'} ({trend})" + (f' — "{excerpt}"' if excerpt else "")
    return {"trailing_4": miles(4), "trailing_12": miles(12), "proven_peak": round(proven_peak, 1),
            "threshold_minutes": run_stim.get("threshold_minutes") or 0,
            "ride_aerobic_minutes": ride_stim.get("aerobic_minutes") or 0,
            "ride_threshold_minutes": ride_stim.get("threshold_minutes") or 0,
            "speed_points": speed_week.get("speed_work") or 0,
            "safe_speed_limit": speed_week.get("work_line") or 0,
            "near_sprint_limit": speed_week.get("top_line") or 0,
            "threshold_pace": speed_week.get("cs_pace") or "",
            "injury_trend": trend, "injury_summary": injury_summary,
            "sources": list(PERMITTED_SOURCES)}


def ride_week_evidence(db, user_id, start, races=None):
    """Permitted ride distance and stimulus for one calendar week, for an optional suggestion."""
    from . import source_policy, stimulus
    start = plan.week_start(start)
    end = start + timedelta(days=6)
    filtered = source_policy.filtered_db(db, user_id, "ai")
    conn = filtered.connect()
    clause, sources = source_policy.sql_filter("ai")
    rows = conn.execute(
        f"SELECT distance_meters,workout_category,activity_type FROM trainer_imported_workouts "
        f"WHERE user_id=? AND started_at>=? AND started_at<? AND {clause}",
        (user_id, start.isoformat(), (end + timedelta(days=1)).isoformat(), *sources),
    ).fetchall()
    ride_miles = sum(float(r["distance_meters"] or 0) for r in rows
                     if str(r["workout_category"] or "").startswith("ride")
                     or str(r["activity_type"] or "").lower() in ("ride", "cycling")) / 1609.344
    stored = stimulus.stored_history(filtered, user_id, today=end, races=races, windows=(7,))
    ride = stored["history"]["windows"][7]["ride"]
    aerobic = float(ride.get("aerobic_minutes") or 0)
    threshold = float(ride.get("threshold_minutes") or 0)
    substantial = aerobic >= 90 or ride_miles >= 25 or threshold >= 15
    offset = 20 if aerobic >= 150 or ride_miles >= 40 else (15 if substantial else 0)
    return {"ride_miles": round(ride_miles, 1), "ride_aerobic_minutes": round(aerobic, 1),
            "ride_threshold_minutes": round(threshold, 1), "substantial": substantial,
            "suggested_offset_pct": offset, "suggested_threshold": threshold >= 15}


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


def accept(draft_plan, store, *, weeks_limit=None, skip_existing=False, replace_existing=False):
    """Persist an approved draft atomically in intent: preflight target weeks before writing."""
    if not draft_plan.get("can_accept"):
        raise Invalid("A coach-supported draft needs coach review before acceptance.")
    selected = list(draft_plan.get("weeks", []))
    if weeks_limit is not None:
        selected = selected[:max(1, int(weeks_limit))]
    to_write = []
    for week in selected:
        if store.sessions(week["start"]):
            if replace_existing:
                to_write.append((week, True))
                continue
            if skip_existing:
                continue
            raise Conflict("One of those weeks already has a plan. Nothing was changed.")
        to_write.append((week, False))
    for week, should_clear in to_write:
        if should_clear and hasattr(store, "clear_planned_week"):
            store.clear_planned_week(week["start"])
        store.save_week(week["start"], miles_target=week["target_miles"], goals=[draft_plan["goal"]])
        for session in week["sessions"]:
            store.add_session(session["day"], session["kind"], session["title"], session.get("miles"),
                              session.get("slot", ""), session.get("details", ""), session.get("strides", 0))
    return len(to_write)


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
