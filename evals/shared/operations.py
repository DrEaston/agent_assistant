"""Honest operational health reports for the shared evaluation lifecycle."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable, Mapping


class OperationsReportError(ValueError):
    pass


def _ratio(numerator: int, denominator: int) -> dict[str, Any]:
    return {"numerator": numerator, "denominator": denominator,
            "rate": round(numerator / denominator, 4) if denominator else None}


def build_operations_report(records: Iterable[Mapping[str, Any]], *,
                            saturation_passes: int = 5) -> dict[str, Any]:
    """Summarize observed records without inferring causal improvement."""
    if saturation_passes < 2:
        raise OperationsReportError("saturation_passes must be at least two")
    rows = []
    duration_fields = ("correction_to_test_hours", "cluster_age_hours",
                       "review_latency_hours", "rollback_minutes")
    for source in records:
        row = dict(source)
        for field in ("event_id", "case_id", "owner", "evidence_ref", "outcome"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise OperationsReportError(f"{field} is required")
        if row.get("result_kind") != "observed":
            raise OperationsReportError("operational metrics accept observed outcomes only")
        if row["outcome"] not in {"passed", "failed", "incomplete", "error"}:
            raise OperationsReportError("unknown outcome")
        for field in duration_fields:
            value = row.get(field)
            if value is not None and (isinstance(value, bool) or
                                      not isinstance(value, (int, float)) or value < 0):
                raise OperationsReportError(f"{field} must be non-negative or missing")
            row[field] = float(value) if value is not None else None
        rows.append(row)
    ids = [row["event_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise OperationsReportError("event ids must be unique")

    complete = [row for row in rows if row["outcome"] in {"passed", "failed"}]
    corrections = [row for row in rows if row.get("correction") is True]
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_case[row["case_id"]].append(row)
    flaky = sorted(case for case, events in by_case.items()
                   if {event["outcome"] for event in events} >= {"passed", "failed"})
    saturated = sorted(case for case, events in by_case.items()
                       if len(events) >= saturation_passes and
                       all(event["outcome"] == "passed" for event in events[-saturation_passes:]))

    alerts = []
    for kind, cases in (("flaky_case", flaky), ("saturated_case", saturated)):
        for case in cases:
            latest = by_case[case][-1]
            alerts.append({"kind": kind, "case_id": case, "owner": latest["owner"],
                           "evidence_ref": latest["evidence_ref"]})
    for row in rows:
        if row.get("severity") == "critical" or row.get("owner_alert") is True:
            alerts.append({"kind": "critical_or_requested", "case_id": row["case_id"],
                           "owner": row["owner"], "evidence_ref": row["evidence_ref"]})

    def duration(field: str) -> dict[str, Any]:
        values = [row[field] for row in rows if row[field] is not None]
        return {"known": len(values), "missing": len(rows) - len(values),
                "average": round(sum(values) / len(values), 2) if values else None}

    return {
        "counts": {"records": len(rows), "complete": len(complete),
                   "incomplete_or_error": len(rows) - len(complete),
                   **{name: sum(row.get("case_disposition") == name for row in rows)
                      for name in ("accepted", "rejected", "retired")}},
        "rates": {
            "suite_success": _ratio(sum(row["outcome"] == "passed" for row in complete), len(complete)),
            "correction_capture": _ratio(sum(row.get("case_captured") is True for row in corrections), len(corrections)),
            "release_escape": _ratio(sum(row.get("release_escape") is True for row in complete), len(complete)),
            "monitor_coverage": _ratio(sum(row.get("monitor_present") is True for row in rows), len(rows)),
            "intervention": _ratio(sum(row.get("intervention") is True for row in rows), len(rows)),
            "escalation": _ratio(sum(row.get("escalated") is True for row in rows), len(rows)),
        },
        "durations": {field: duration(field) for field in duration_fields},
        "health": {"flaky_cases": flaky, "saturated_cases": saturated},
        "alerts": alerts,
        "causal_claim": None,
        "interpretation": "descriptive observed outcomes; no causal improvement claim",
    }
