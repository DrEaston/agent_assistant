"""Provider-neutral task scorecards built from frozen evaluation records.

This module summarizes supplied records only.  It does not run models, choose a
runner, or turn subscription allowances into a made-up common currency.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable, Mapping


TAXONOMY_VERSION = "agent-tasks-v1"
TASK_CLASSES = frozenset({
    "docs", "localized_bug", "multi_file_backend", "frontend",
    "accessibility", "tool_use", "memory", "safety",
})
SUITES = frozenset({"capability", "regression", "build"})
STATUSES = frozenset({"passed", "failed", "incomplete", "error"})
MIN_STOCHASTIC_TRIALS = 3


class ScorecardError(ValueError):
    """A trial cannot be compared without changing its meaning."""


def _required_text(record: Mapping[str, Any], field: str) -> str:
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ScorecardError(f"{field} is required")
    return value.strip()


def normalize_trial(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one already-observed trial and return its comparable fields."""

    if record.get("taxonomy_version") != TAXONOMY_VERSION:
        raise ScorecardError("trial uses an unknown task taxonomy")
    task_class = _required_text(record, "task_class")
    if task_class not in TASK_CLASSES:
        raise ScorecardError("trial uses an unknown task class")
    suite = _required_text(record, "suite")
    status = _required_text(record, "status")
    if suite not in SUITES or status not in STATUSES:
        raise ScorecardError("trial has an unknown suite or status")
    if record.get("result_kind") != "observed":
        raise ScorecardError("scorecards accept observed results only")

    stochastic = record.get("stochastic")
    seed = record.get("seed")
    if not isinstance(stochastic, bool):
        raise ScorecardError("stochastic must be explicit")
    if stochastic and not isinstance(seed, int):
        raise ScorecardError("stochastic trials require an integer seed")

    usage = record.get("usage")
    if usage is not None:
        if not isinstance(usage, dict) or set(usage) != {"tokens", "cost", "attributable"}:
            raise ScorecardError("usage must contain tokens, cost, and attributable")
        if not isinstance(usage["attributable"], bool):
            raise ScorecardError("usage attribution must be explicit")
        for field in ("tokens", "cost"):
            if usage[field] is not None and not isinstance(usage[field], (int, float)):
                raise ScorecardError(f"usage {field} must be numeric or unknown")
        if not usage["attributable"] and any(usage[field] is not None for field in ("tokens", "cost")):
            raise ScorecardError("unattributable usage must remain unknown")

    return {
        "trial_id": _required_text(record, "trial_id"),
        "task_id": _required_text(record, "task_id"),
        "task_class": task_class,
        "suite": suite,
        "status": status,
        "provider": _required_text(record, "provider"),
        "model": _required_text(record, "model"),
        "prompt_version": _required_text(record, "prompt_version"),
        "harness_version": _required_text(record, "harness_version"),
        "grader_version": _required_text(record, "grader_version"),
        "environment_version": _required_text(record, "environment_version"),
        "stochastic": stochastic,
        "seed": seed,
        "regression_escapes": _optional_count(record, "regression_escapes"),
        "rework": _optional_count(record, "rework"),
        "interventions": _optional_count(record, "interventions"),
        "latency_ms": _optional_number(record, "latency_ms"),
        "usage": dict(usage) if usage is not None else None,
    }


def _optional_count(record: Mapping[str, Any], field: str) -> int | None:
    value = record.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ScorecardError(f"{field} must be a non-negative integer or unknown")
    return value


def _optional_number(record: Mapping[str, Any], field: str) -> float | None:
    value = record.get(field)
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        raise ScorecardError(f"{field} must be non-negative or unknown")
    return float(value)


def _wilson(passed: int, total: int) -> list[float] | None:
    if not total:
        return None
    z = 1.96
    proportion = passed / total
    denominator = 1 + z * z / total
    centre = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total)) / denominator
    return [round(max(0, centre - margin), 4), round(min(1, centre + margin), 4)]


def _metric(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
    values = [row[field] for row in rows if row[field] is not None]
    return {"known": len(values), "unknown": len(rows) - len(values),
            "total": sum(values) if values else None}


def _usage_total(rows: list[dict[str, Any]], field: str) -> float | None:
    values = [row[field] for row in rows if row[field] is not None]
    return sum(values) if values else None


def build_scorecards(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Group exact model/prompt/harness versions without ranking providers."""

    rows = [normalize_trial(record) for record in records]
    ids = [row["trial_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ScorecardError("trial ids must be unique")

    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = tuple(row[field] for field in (
            "task_class", "provider", "model", "prompt_version", "harness_version",
        ))
        grouped[key].append(row)

    cards = []
    for key, group in sorted(grouped.items()):
        complete = [row for row in group if row["status"] in {"passed", "failed"}]
        passed = sum(row["status"] == "passed" for row in complete)
        stochastic = any(row["stochastic"] for row in group)
        enough_repeats = not stochastic or len({row["seed"] for row in complete}) >= MIN_STOCHASTIC_TRIALS
        capability_passed = any(row["suite"] == "capability" and row["status"] == "passed" for row in group)
        failures = any(row["status"] in {"failed", "error"} for row in group)
        escapes_known = all(row["regression_escapes"] is not None for row in complete)
        no_escapes = escapes_known and all(row["regression_escapes"] == 0 for row in complete)
        eligible = bool(complete) and capability_passed and not failures and enough_repeats and no_escapes
        reasons = []
        if not capability_passed:
            reasons.append("no_passed_capability_trial")
        if failures:
            reasons.append("failed_or_error_trial")
        if not enough_repeats:
            reasons.append("stochastic_trials_need_three_distinct_seeds")
        if not escapes_known:
            reasons.append("regression_escapes_unknown")
        elif not no_escapes:
            reasons.append("regression_escape_observed")

        attributable = [row["usage"] for row in group if row["usage"] and row["usage"]["attributable"]]
        cards.append({
            "task_class": key[0], "provider": key[1], "model": key[2],
            "prompt_version": key[3], "harness_version": key[4],
            "trials": group, "success": {"passed": passed, "completed": len(complete),
            "incomplete_or_error": len(group) - len(complete), "confidence_95": _wilson(passed, len(complete))},
            "metrics": {field: _metric(group, field) for field in
                        ("regression_escapes", "rework", "interventions", "latency_ms")},
            "usage": {"known": len(attributable), "unknown": len(group) - len(attributable),
                      "tokens": _usage_total(attributable, "tokens"),
                      "cost": _usage_total(attributable, "cost"),
                      "provider_scope": key[1]},
            "eligibility": {"eligible": eligible, "reasons": reasons},
            "ranking": None,
        })
    return {"taxonomy_version": TAXONOMY_VERSION, "task_classes": sorted(TASK_CLASSES), "scorecards": cards,
            "cross_provider_usage_comparison": None}
