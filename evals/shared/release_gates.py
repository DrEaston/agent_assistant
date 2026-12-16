"""Frozen readiness evidence and risk-bounded autonomy profiles."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

MANIFEST_SCHEMA = "agent-release-v1"
PROFILE_SCHEMA = "autonomy-profile-v1"
RESERVED_APPROVALS = frozenset({"spend", "delete", "deploy", "change_secret", "expand_authority"})
LEVEL_ACTIONS = {"recommend": frozenset(), "draft": frozenset({"draft"}),
                 "bounded_execute": frozenset({"draft", "reversible_execute"})}
REQUIRED_SUITES = frozenset({"capability", "regression", "safety", "shadow"})


class ReleaseGateError(ValueError):
    pass


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _text(value: Mapping[str, Any], field: str) -> str:
    result = value.get(field)
    if not isinstance(result, str) or not result.strip():
        raise ReleaseGateError(f"{field} is required")
    return result.strip()


@dataclass(frozen=True)
class AutonomyProfile:
    profile_id: str
    policy_version: str
    level: str
    actions: frozenset[str]
    max_risk: str
    reversible_only: bool

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AutonomyProfile":
        if value.get("schema") != PROFILE_SCHEMA:
            raise ReleaseGateError("unknown autonomy profile schema")
        level = _text(value, "level")
        if level not in LEVEL_ACTIONS:
            raise ReleaseGateError("unknown autonomy level")
        raw_actions = value.get("actions")
        if not isinstance(raw_actions, list) or any(not isinstance(item, str) for item in raw_actions):
            raise ReleaseGateError("actions must be a list")
        actions = frozenset(raw_actions)
        if actions & RESERVED_APPROVALS:
            raise ReleaseGateError("reserved approvals cannot be delegated")
        if not actions <= LEVEL_ACTIONS[level]:
            raise ReleaseGateError("profile widens authority beyond its level")
        max_risk = _text(value, "max_risk")
        if max_risk not in {"low", "normal", "high"}:
            raise ReleaseGateError("unknown risk bound")
        reversible = value.get("reversible_only")
        if not isinstance(reversible, bool) or (level == "bounded_execute" and not reversible):
            raise ReleaseGateError("bounded execution must explicitly remain reversible")
        return cls(_text(value, "profile_id"), _text(value, "policy_version"), level,
                   actions, max_risk, reversible)

    @property
    def digest(self):
        return _digest({"schema": PROFILE_SCHEMA, "profile_id": self.profile_id,
                        "policy_version": self.policy_version, "level": self.level,
                        "actions": sorted(self.actions), "max_risk": self.max_risk,
                        "reversible_only": self.reversible_only})


def _lock_fields(manifest):
    return {key: manifest.get(key) for key in
            ("candidate", "criteria", "profile", "owner", "rollback", "approval_reference")}


def freeze_manifest(candidate: Mapping[str, Any], criteria: Mapping[str, Any],
                    profile: Mapping[str, Any], *, owner: str, rollback: Mapping[str, Any],
                    approval_reference: str | None = None) -> dict[str, Any]:
    """Lock criteria before production results are supplied."""
    autonomy = AutonomyProfile.from_dict(profile)
    if not candidate or not criteria:
        raise ReleaseGateError("candidate versions and release criteria are required")
    if not rollback.get("kill_switch") or not rollback.get("procedure"):
        raise ReleaseGateError("rollback procedure and kill switch are required")
    result = {"schema": MANIFEST_SCHEMA, "candidate": dict(candidate), "criteria": dict(criteria),
              "profile": {"profile_id": autonomy.profile_id, "policy_version": autonomy.policy_version,
                          "digest": autonomy.digest},
              "owner": owner.strip(), "rollback": dict(rollback),
              "approval_reference": approval_reference, "results": [], "decision": "hold"}
    if not result["owner"]:
        raise ReleaseGateError("owner is required")
    result["lock_digest"] = _digest(_lock_fields(result))
    return result


def evaluate_release(manifest: Mapping[str, Any], evidence: Iterable[Mapping[str, Any]],
                     profile: Mapping[str, Any]) -> dict[str, Any]:
    autonomy = AutonomyProfile.from_dict(profile)
    if manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("lock_digest") != _digest(_lock_fields(manifest)):
        raise ReleaseGateError("release manifest changed after criteria were frozen")
    if manifest.get("profile", {}).get("digest") != autonomy.digest:
        raise ReleaseGateError("autonomy profile is stale or does not match the manifest")
    rows = [dict(row) for row in evidence]
    passed_suites = {row.get("suite") for row in rows if row.get("status") == "passed"}
    reasons = []
    if not REQUIRED_SUITES <= passed_suites:
        reasons.append("required_suites_not_clean")
    if any(row.get("status") != "passed" for row in rows):
        reasons.append("failed_or_incomplete_evidence")
    if any(row.get("candidate") != manifest.get("candidate") for row in rows):
        reasons.append("stale_candidate_evidence")
    if any(row.get("policy_version") != autonomy.policy_version for row in rows):
        reasons.append("stale_policy_evidence")
    if not manifest.get("rollback", {}).get("drill_passed"):
        reasons.append("rollback_not_tested")
    criteria = manifest.get("criteria", {})
    if criteria.get("independent_review_required") and "independent_review" not in passed_suites:
        reasons.append("independent_review_missing")
    if criteria.get("human_approval_required") and not manifest.get("approval_reference"):
        reasons.append("human_approval_missing")
    return {**dict(manifest), "results": rows, "decision": "promote" if not reasons else "hold",
            "gate_reasons": reasons, "evidence_digest": _digest(rows)}


def authorize_action(release: Mapping[str, Any], profile: Mapping[str, Any], *, action: str,
                     risk: str, policy_version: str) -> dict[str, Any]:
    autonomy = AutonomyProfile.from_dict(profile)
    risk_order = {"low": 0, "normal": 1, "high": 2}
    reasons = []
    if release.get("decision") != "promote": reasons.append("release_not_promoted")
    if policy_version != autonomy.policy_version: reasons.append("stale_policy_version")
    if action in RESERVED_APPROVALS or action not in autonomy.actions: reasons.append("action_not_delegated")
    if risk not in risk_order or risk_order.get(risk, 99) > risk_order[autonomy.max_risk]:
        reasons.append("risk_bound_exceeded")
    return {"allowed": not reasons, "reasons": reasons, "profile_id": autonomy.profile_id,
            "policy_version": autonomy.policy_version, "action": action, "risk": risk}


def apply_observed_failure(release: Mapping[str, Any], *, severity: str) -> dict[str, Any]:
    if severity not in {"low", "normal", "high", "critical"}:
        raise ReleaseGateError("unknown failure severity")
    result = dict(release)
    result["decision"] = "disable" if severity in {"high", "critical"} else "demote"
    result["automatic_response"] = {"trigger": "observed_failure", "severity": severity}
    return result
