"""Deterministic, read-only Trainer V2 guidance (Studio #251).

The caller assembles only evidence it is allowed to use. This module deliberately has no database, model, or page
dependency, so a connector, coach view, or self-coached planner can reuse the same guarded decision.
"""

from hashlib import sha256
import json

from . import coaching


VERSION = "guidance-v1"
DECISIONS = ("maintain", "progress", "modify", "review")
PERMITTED_AI_SOURCES = frozenset(("coros", "fit", "manual", "trainer_plan", "stimulus-v1"))


def _number(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _decision_id(inputs, decision):
    stable = json.dumps({"version": VERSION, "inputs": inputs, "decision": decision}, sort_keys=True,
                        separators=(",", ":"), default=str)
    return sha256(stable.encode("utf-8")).hexdigest()[:16]


def recommend(inputs):
    """Return one guarded daily/weekly recommendation from a plain, serializable input mapping.

    Expected fields are intentionally explicit: mode, goal, block_purpose, session_intent, planned_load,
    completed_load, prior_week_load, consistent_weeks, recovery (good/mixed/poor), symptoms, interrupted_days,
    coach_change_pending, stimulus, evidence, and missing. Unknown fields are ignored for forward compatibility.
    """
    data = dict(inputs or {})
    mode = data.get("mode", "self_coached")
    if mode not in ("coached", "self_coached"):
        raise ValueError("mode must be coached or self_coached")

    planned = max(0.0, _number(data.get("planned_load")))
    completed = max(0.0, _number(data.get("completed_load")))
    prior = max(0.0, _number(data.get("prior_week_load")))
    recovery = data.get("recovery") or "unknown"
    symptoms = [str(x).strip() for x in data.get("symptoms", []) if str(x).strip()]
    missing = sorted(set(str(x) for x in data.get("missing", []) if str(x)))
    evidence = []
    restricted = []
    for item in data.get("evidence", []):
        row = dict(item)
        source = str(row.get("source", "unknown")).lower()
        row["ai_eligible"] = source in PERMITTED_AI_SOURCES
        (evidence if row["ai_eligible"] else restricted).append(row)

    reasons = []
    alternatives = []
    decision = "maintain"
    confidence = "high"

    # Safety gates have precedence over training optimization.
    if symptoms:
        decision, confidence = "review", "high"
        reasons.append("Symptoms were reported; reduce or stop the session and seek qualified review if needed.")
        alternatives = ["Rest or choose symptom-free easy movement", "Ask a qualified professional before progressing"]
    elif recovery == "poor":
        decision = "modify"
        reasons.append("Recovery feedback is poor, so the conservative option takes priority.")
        alternatives = ["Reduce duration or intensity", "Replace the session with recovery"]
    elif int(_number(data.get("interrupted_days"))) >= 4:
        decision = "modify"
        reasons.append("Training was interrupted; resume familiar work before progressing.")
        alternatives = ["Repeat the last familiar week", "Start with an easy session"]
    elif prior and planned > prior * 1.10:
        decision = "modify"
        reasons.append("Planned load is more than 10% above the prior week.")
        alternatives = ["Cap the week at a 10% increase", "Repeat the prior week's load"]
    elif mode == "coached" and data.get("coach_change_pending"):
        decision = "review"
        reasons.append("The suggestion conflicts with a coach plan and needs explicit athlete/coach acceptance.")
        alternatives = ["Keep the coach's current session", "Discuss and accept a change together"]
    elif missing or recovery == "unknown" or not evidence:
        # No permitted evidence (for example only Strava-derived rows) counts as missing data: never progress on it.
        decision, confidence = "maintain", "low"
        reasons.append("There is not enough current evidence to justify progression.")
        alternatives = ["Repeat a familiar session", "Add recovery feedback before changing the plan"]
    elif int(_number(data.get("consistent_weeks"))) >= 3 and recovery == "good" and completed >= planned * 0.9:
        decision, confidence = "progress", "medium"
        reasons.append("At least three consistent weeks, good recovery and near-complete planned work support a small progression.")
        alternatives = ["Increase one familiar stimulus by no more than 5%", "Maintain the current week"]
    else:
        reasons.append("Current evidence supports repeating familiar work rather than adding novelty.")
        alternatives = ["Maintain the planned session", "Repeat a familiar stimulus"]

    if not evidence:
        if decision != "review":
            confidence = "low"
        missing = sorted(set(missing + ["permitted_evidence"]))
    result = {
        "version": VERSION, "decision": decision, "confidence": confidence,
        "goal": data.get("goal", ""), "block_purpose": data.get("block_purpose", ""),
        "session_intent": data.get("session_intent", ""), "reasons": reasons,
        "alternatives": alternatives, "missing": missing, "evidence": evidence,
        "restricted_evidence": restricted, "requires_acceptance": decision != "maintain",
        "automatic_plan_change": False, "clinical": False,
    }
    # Keep the existing public contract while exposing the reviewed methodology
    # and a renderer-safe conversation payload. The renderer receives no plan
    # write capability and can cite only the references supplied here.
    rule_id = {
        ("review", True): "safety.symptom",
        ("review", False): "authority.coach_conflict",
        ("modify", False): "response.poor_tolerance",
        ("progress", False): "response.stable",
        ("maintain", False): "response.familiar" if confidence != "low" else "evidence.missing",
    }.get((decision, bool(symptoms)), "response.familiar")
    reference_ids = {
        "safety.symptom": ("E6",), "authority.coach_conflict": ("E7",),
        "response.poor_tolerance": ("E6", "E7"), "response.stable": ("E6", "E7", "E13"),
        "evidence.missing": ("E6", "E7"), "response.familiar": ("E6", "E7"),
    }[rule_id]
    result.update({
        "rule_id": rule_id, "rule_version": coaching.VERSION,
        "references": [{"id": key, "class": coaching.SOURCES[key][0], "claim": coaching.SOURCES[key][1]}
                       for key in reference_ids],
        "provisional_constants": coaching.PROVISIONAL,
    })
    result["decision_id"] = _decision_id(data, decision)
    result["conversation"] = coaching.explain({
        "decision_id": result["decision_id"], "decision": decision,
        "reason": reasons[0], "alternatives": alternatives, "references": result["references"],
    })
    return result
