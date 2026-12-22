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

    canonical = coaching.decide({**data, "symptoms": symptoms, "evidence": evidence + restricted,
                                 "missing": missing, "recovery": recovery,
                                 "coach_conflict": bool(data.get("coach_conflict") or
                                                        (mode == "coached" and data.get("coach_change_pending"))),
                                 "tolerance": data.get("tolerance") or
                                              ("as_intended" if completed >= planned * .9 else "unknown"),
                                 "comparable_exposures": data.get("comparable_exposures",
                                                                  data.get("consistent_weeks", 0))})
    decision, confidence = canonical["decision"], canonical["confidence"]
    reasons, alternatives = [canonical["reason"]], canonical["alternatives"]
    missing, evidence, restricted = canonical["missing"], canonical["evidence"], canonical["restricted_evidence"]
    # Preserve the original guidance API name while the canonical engine uses
    # the more descriptive internal term.
    missing = ["permitted_evidence" if item == "permitted_recent_history" else item for item in missing]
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
    result.update({
        "rule_id": canonical["rule_id"], "rule_version": coaching.VERSION,
        "references": canonical["references"],
        "provisional_constants": coaching.PROVISIONAL,
    })
    result["decision_id"] = _decision_id(data, decision)
    result["conversation"] = coaching.explain({
        "decision_id": result["decision_id"], "decision": decision,
        "reason": reasons[0], "alternatives": alternatives, "references": result["references"],
    })
    return result
