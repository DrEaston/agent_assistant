"""Deterministic, source-backed Trainer V2 coaching rules (Studio #345)."""

from copy import deepcopy
from hashlib import sha256
import json

VERSION = "coaching-methodology-v1"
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
        "interruption.logistical": data.get("missed_reason") == "logistical",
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
        "interruption.logistical": ("maintain", "medium", "A logistical miss does not justify catch-up loading.", ["Keep the sequence if spacing remains", "Drop the missed session"], ["E7"]),
        "transition.taper": ("modify", "medium", "Reduce volume while retaining a familiar intensity signal.", ["Reduce volume progressively", "Retain familiar intensity and usual frequency where tolerated"], ["E3"]),
        "transition.block_exit": ("progress", "medium", "Block exit evidence supports greater event specificity.", ["Change one specificity lever", "Repeat the current stimulus"], ["E1", "E13"]),
        "response.stable": ("progress", "medium", "Comparable exposures and stable recovery allow one small progression.", ["Progress exactly one familiar lever", "Maintain the exposure"], ["E6", "E7", "E13"]),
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
                   controlled=False, double_threshold_selected=False):
    pace = threshold_pace or "current controlled threshold effort"
    event = event if event in ("800_mile", "5k_10k", "half_marathon", "marathon") else "marathon"
    primary = {
        "800_mile": "Aerobic support" if profile == "speed" else "Aerobic power",
        "5k_10k": "Controlled aerobic power", "half_marathon": "Aerobic strength", "marathon": "Aerobic durability",
    }[event]
    destination = {
        "800_mile": "Repeated race-rhythm fractions", "5k_10k": "Accumulated 5K/10K-rhythm work",
        "half_marathon": "Longer broken or continuous event-demand work",
        "marathon": "Fueled long-run segments near marathon demand",
    }[event]
    workouts = [{"title": primary, "intent": destination.lower(),
                 "details": f"Familiar controlled work using {pace}; change only one lever next time."}]
    workouts.append({"title": "Alactic speed" if event == "800_mile" else "Neuromuscular maintenance",
                     "intent": "maintain speed and mechanics", "details": "Relaxed repetitions with full recovery."})
    if phase == "race_specific":
        workouts.append({"title": "Race-specific progression", "intent": destination.lower(),
                         "details": "Change rep length, pace or recovery, not all three."})
    available = advanced and controlled and double_threshold_selected
    if available:
        workouts.append({"title": "Selected double-threshold option", "intent": "advanced controlled accumulation",
                         "details": "Requires explicit selection and reliable internal-load feedback."})
    return {"event": event, "profile": profile, "destination": destination, "workouts": workouts[:3],
            "double_threshold_available": available, "references": ["E1", "E9", "E13"]}


def explain(result):
    refs = ", ".join(x["id"] for x in result.get("references", ())) or "no external reference"
    return {"decision_id": result["decision_id"], "decision": result["decision"],
            "message": f"{result['reason']} Options: {'; '.join(result['alternatives'])}. Sources: {refs}.",
            "references": deepcopy(result.get("references", [])), "automatic_plan_change": False}
