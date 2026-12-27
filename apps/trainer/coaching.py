"""Deterministic, source-backed Trainer V2 coaching rules (Studio #345)."""

from copy import deepcopy
from hashlib import sha256
import json

VERSION = "coaching-methodology-v2"
PERMITTED = frozenset(("coros", "fit", "manual", "trainer_plan", "stimulus-v1"))
SOURCES = {
    "E1": ("empirical", "Most running remains low intensity; hard sessions are purposeful."),
    "E3": ("empirical", "Tapers reduce volume while retaining familiar intensity and frequency."),
    "E4": ("empirical", "No weekly percentage is a validated universal injury-prevention rule."),
    "E6": ("consensus", "Work, response, symptoms and non-sport stress are interpreted together."),
    "E7": ("practice_framework", "Performed work, tolerance and readiness form a monitoring cycle."),
    "E9": ("empirical", "Middle-distance athletes lie on a speed-endurance continuum."),
    "E13": ("coach_practice", "Specificity changes pace, repetition volume or recovery."),
}
PROVISIONAL = {
    "volume_progression_cap": {"value": .05, "class": "provisional_policy", "sources": ["E4"]},
    "prior_load_cap": {"value": .10, "class": "provisional_policy", "sources": ["E4"]},
    "completion_context": {"value": .90, "class": "provisional_policy", "sources": ["E6", "E7"]},
}


def _id(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode()).hexdigest()[:16]


def decide(inputs):
    data = deepcopy(dict(inputs or {}))
    evidence, restricted = [], []
    for item in data.get("evidence", ()):
        row = dict(item); row["source"] = str(row.get("source", "unknown")).lower()
        row["ai_eligible"] = row["source"] in PERMITTED
        (evidence if row["ai_eligible"] else restricted).append(row)
    missing = sorted({str(x) for x in data.get("missing", ()) if x})
    values = {
        "safety.symptom": bool(data.get("symptoms") or data.get("worsening_symptoms") or data.get("function_limited")),
        "authority.coach_conflict": bool(data.get("coach_conflict")),
        "evidence.missing": bool(missing or data.get("recovery", "unknown") == "unknown" or not evidence),
        "response.poor_tolerance": data.get("tolerance") in ("poor", "worse") or data.get("recovery") in ("poor", "worsening"),
        "interruption.return": int(data.get("interrupted_days") or 0) >= 4,
        "interruption.logistical": data.get("missed_reason") == "logistical",
        "load.above_prior": bool(float(data.get("prior_week_load") or 0) and
                                 float(data.get("planned_load") or 0) > float(data.get("prior_week_load")) * 1.10),
        "transition.taper": bool(data.get("taper_ready")),
        "transition.block_exit": bool(data.get("block_exit_met")),
        "response.stable": (int(data.get("comparable_exposures") or 0) >= 2 and data.get("recovery") == "good"
                            and data.get("tolerance") in ("good", "as_intended")),
    }
    rule = next((key for key, active in values.items() if active), "response.familiar")
    choices = {
        "safety.symptom": ("review", "high", "Symptoms take priority over progression.", ["Remove implicated intensity or impact", "Choose symptom-free recovery or qualified review"], ["E6"]),
        "authority.coach_conflict": ("review", "high", "The coach instruction is preserved until explicit review.", ["Keep the coach plan", "Review the alternative together"], ["E7"]),
        "evidence.missing": ("maintain", "low", "Permitted evidence is incomplete, so familiar work is safest.", ["Repeat a familiar session", "Supply the smallest missing input"], ["E6", "E7"]),
        "response.poor_tolerance": ("modify", "medium", "Poor tolerance calls for reducing one lever; missed work is not repaid.", ["Reduce volume, intensity or density", "Use a familiar recovery substitute"], ["E6", "E7"]),
        "interruption.return": ("modify", "medium", "After an interruption, resume familiar work without catch-up loading.", ["Repeat the last familiar week", "Start with easy running"], ["E6", "E7"]),
        "interruption.logistical": ("maintain", "medium", "A logistical miss does not justify catch-up loading.", ["Keep the sequence if spacing remains", "Drop the missed session"], ["E7"]),
        "load.above_prior": ("modify", "medium", "The proposed load exceeds the conservative prior-load guardrail.", ["Cap the increase at 10%", "Repeat the prior load"], ["E4", "E7"]),
        "transition.taper": ("modify", "medium", "Reduce volume while retaining a familiar intensity signal.", ["Reduce volume progressively", "Retain familiar intensity and usual frequency where tolerated"], ["E3"]),
        "transition.block_exit": ("progress", "medium", "Block exit evidence supports greater event specificity.", ["Change one specificity lever", "Repeat the current stimulus"], ["E1", "E13"]),
        "response.stable": ("progress", "medium", "Comparable exposures and stable recovery allow one small progression.", ["Progress exactly one familiar lever by no more than 5%", "Maintain the exposure"], ["E6", "E7", "E13"]),
        "response.familiar": ("maintain", "medium", "The response supports familiar work but not added novelty.", ["Repeat the stimulus", "Add response feedback"], ["E6", "E7"]),
    }
    decision, confidence, reason, alternatives, refs = choices[rule]
    if rule == "evidence.missing" and not evidence:
        missing = sorted(set(missing + ["permitted_recent_history"]))
    result = {"rule_id": rule, "rule_version": VERSION, "decision": decision, "confidence": confidence,
              "reason": reason, "alternatives": alternatives, "missing": missing, "evidence": evidence,
              "restricted_evidence": restricted,
              "references": [{"id": key, "class": SOURCES[key][0], "claim": SOURCES[key][1]} for key in refs],
              "provisional_constants": deepcopy(PROVISIONAL), "automatic_plan_change": False,
              "requires_acceptance": decision != "maintain", "coach_conflict": bool(data.get("coach_conflict"))}
    result["decision_id"] = _id({"version": VERSION, "inputs": data, "rule": rule, "decision": decision})
    return result


def progress_one_lever(session, lever, amount):
    if lever not in ("volume", "pace", "recovery"):
        raise ValueError("Progress volume, pace or recovery, one at a time.")
    result = deepcopy(session); before = {key: result.get(key) for key in ("volume", "pace", "recovery")}
    result[lever] = amount; result["progressed_lever"] = lever
    if [key for key in before if before[key] != result.get(key)] != [lever]:
        raise ValueError("A progression must change exactly one lever.")
    return result


def stimulus_slots(event, profile="balanced", phase="base", threshold_pace="", *, advanced=False,
                   controlled=False, double_threshold_selected=False, threshold_minutes=0,
                   speed_points=0, near_sprint_metres=0, week_index=0, conservative=False,
                   is_deload=False, phase_week_index=None):
    pace = threshold_pace or "current controlled threshold effort"
    event = event if event in ("800_mile", "5k_10k", "half_marathon", "marathon", "general") else "general"
    threshold_minutes = max(0.0, float(threshold_minutes or 0))
    speed_points = max(0.0, float(speed_points or 0))
    near_sprint_metres = max(0.0, float(near_sprint_metres or 0))
    primary = {
        "800_mile": "Aerobic support" if profile == "speed" else "Aerobic power",
        "5k_10k": "Controlled aerobic power", "half_marathon": "Aerobic strength", "marathon": "Aerobic durability",
        "general": "General aerobic development",
    }[event]
    destination = {
        "800_mile": "Repeated race-rhythm fractions", "5k_10k": "Accumulated 5K/10K-rhythm work",
        "half_marathon": "Longer broken or continuous event-demand work",
        "marathon": "Fueled long-run segments near marathon demand",
        "general": "Familiar varied aerobic work",
    }[event]
    event_cap = {"800_mile": 24, "5k_10k": 32, "half_marathon": 40, "marathon": 48, "general": 30}[event]
    threshold_dose = min(threshold_minutes, event_cap)
    if threshold_dose and week_index and phase != "taper" and not is_deload:
        build_steps = max(0, int(week_index) - (int(week_index) // 4))
        progression_cap = min(event_cap, max(threshold_minutes * 1.25, threshold_minutes + 8.0))
        threshold_dose = min(progression_cap, threshold_dose + 2 * build_steps)
    elif threshold_dose and is_deload:
        threshold_dose = max(12.0, round(threshold_dose * 0.75))
    elif threshold_dose and phase == "taper":
        threshold_dose = max(10.0, round(threshold_dose * 0.70))
    formats = {
        "800_mile": "short controlled repetitions" if profile == "speed" else "longer aerobic-power repetitions",
        "5k_10k": "cruise repetitions", "half_marathon": "long blocks", "marathon": "continuous or long blocks",
        "general": "familiar intervals or steady running",
    }
    rep_styles = ("cruise_3", "cruise_short", "tempo_blocks")
    rep_style = "deload" if is_deload or phase == "taper" else rep_styles[max(0, int(week_index)) % len(rep_styles)]
    workouts = []
    if threshold_dose and not conservative:
        deload_note = " Deload/absorption week: reduced volume while keeping rhythm smooth." if is_deload else ""
        workouts.append({"title": primary, "intent": destination.lower(),
                         "dose": {"minutes": round(threshold_dose), "rep_style": rep_style},
                         "details": f"{round(threshold_dose)} minutes as {formats[event]} at {pace}; keep the effort controlled.{deload_note}"})
    if (speed_points or near_sprint_metres) and not conservative:
        metres = min(near_sprint_metres, 600 if event == "800_mile" else 400)
        if is_deload:
            metres = round(metres * 0.75)
        details = (f"Up to {round(metres)} m total as relaxed short repetitions with full recovery."
                   if metres else f"Up to {round(speed_points, 1)} recent-load speed points with full recovery.")
        workouts.append({"title": "Alactic speed" if event == "800_mile" else "Neuromuscular maintenance",
                         "intent": "maintain speed and mechanics", "dose": {"metres": round(metres)}, "details": details})
    if phase == "race_specific" and speed_points and not conservative:
        prescriptions = {
            ("800_mile", "speed"): (6, 400, "controlled 800 m-support rhythm"),
            ("800_mile", "endurance"): (4, 600, "controlled mile-support rhythm"),
            ("800_mile", "balanced"): (5, 400, "controlled middle-distance rhythm"),
            ("5k_10k", "default"): (5, 1000, "controlled 5K/10K-support rhythm"),
            ("half_marathon", "default"): (3, 2000, "controlled half-marathon-support rhythm"),
            ("marathon", "default"): (3, 3000, "controlled marathon-support rhythm"),
            ("general", "default"): (5, 600, "familiar controlled aerobic rhythm"),
        }
        prescription = prescriptions.get((event, profile)) or prescriptions.get((event, "default"))
        if prescription is None:
            prescription = prescriptions[(event, "balanced")]
        reps, metres, rhythm = prescription
        spec_index = int(week_index if phase_week_index is None else phase_week_index)
        if is_deload:
            reps = max(2, reps - 1)
            lever = "deload"
            recovery = "full recovery"
            effort = rhythm
            condition = "Deload week: reduced rep volume to absorb speed work before progressing."
        else:
            step = min(max(spec_index, 0), 2)
            recovery = "full recovery" if step == 0 else "moderately shorter recovery"
            effort = rhythm if step < 2 else f"slightly faster than the prior {rhythm}"
            lever = "familiar" if spec_index == 0 else ("recovery" if spec_index == 1 else
                     ("pace" if spec_index == 2 else "hold"))
            condition = ("Repeat this familiar version first."
                         if step == 0 else
                         "Use this version only after the prior version was completed as intended with stable recovery; otherwise repeat or reduce it.")
        workouts.append({"title": "Race-specific progression" if event != "general" else "Varied aerobic progression",
                         "intent": destination.lower(),
                         "dose": {"reps": reps, "metres": metres, "speed_points": round(speed_points, 1),
                                  "progressed_lever": lever},
                         "details": f"{reps} x {metres} m at {effort} with {recovery}. {condition} "
                                    f"Stay within {round(speed_points, 1)} recent-load speed points."})
    if not workouts:
        workouts.append({"title": "Easy aerobic familiarization", "intent": "establish a safe training baseline",
                         "dose": {"minutes": 0},
                         "details": "No supported intensity dose is available; use easy conversational running only and collect response data."})
    available = advanced and controlled and double_threshold_selected
    if available:
        workouts.append({"title": "Selected double-threshold option", "intent": "advanced controlled accumulation",
                         "dose": {"minutes": round(threshold_dose)},
                         "details": "Requires explicit selection and reliable internal-load feedback."})
    return {"event": event, "profile": profile, "destination": destination, "workouts": workouts[:3],
            "double_threshold_available": available, "references": ["E1", "E9", "E13"]}


def explain(result):
    refs = ", ".join(x["id"] for x in result.get("references", ())) or "no external reference"
    return {"decision_id": result["decision_id"], "decision": result["decision"],
            "message": f"{result['reason']} Options: {'; '.join(result['alternatives'])}. Sources: {refs}.",
            "references": deepcopy(result.get("references", [])), "automatic_plan_change": False}
