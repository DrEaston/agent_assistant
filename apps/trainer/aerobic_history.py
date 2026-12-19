"""Deterministic retrospective aerobic summaries (Studio #261).

This module only describes completed, eligible activity data.  It does not make
training recommendations.  Durations are seconds; aerobic evidence is minutes
from stimulus-v1 and is comparable only for complete weeks with adequate stream
coverage.
"""

from datetime import date, timedelta

from . import source_policy

VERSION = "aerobic-history-v1"
COVERAGE_REQUIRED = 0.80
SOURCE_PRIORITY = {"dieter": 0, "fit": 1, "coros": 2, "zepp": 3, "strava": 9}


def _day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _identity(row):
    """A device activity id joins duplicate provider copies; otherwise keep the source id distinct."""
    shared = row.get("device_activity_id") or row.get("canonical_id")
    return str(shared) if shared else f"{row.get('source', '')}:{row.get('session_id', '')}"


def _eligible_unique(rows, use):
    eligible = [dict(row) for row in rows if source_policy.allows(row.get("source"), use)]
    chosen = {}
    for row in eligible:
        key = _identity(row)
        rank = SOURCE_PRIORITY.get(str(row.get("source") or "").lower(), 99)
        current = chosen.get(key)
        if current is None or rank < current[0]:
            chosen[key] = (rank, row)
    return [item[1] for item in chosen.values()]


def report(sessions, through, weeks=12, use="ai"):
    """Return weekly run/ride duration and coverage-qualified aerobic evidence.

    Input rows use ``duration_seconds`` and ``coverage_seconds`` in seconds and
    ``aerobic_minutes`` from stimulus-v1.  ``source`` is checked per row, before
    duplicate source copies are collapsed by device/canonical activity id.
    """
    through = _day(through)
    first_monday = through - timedelta(days=through.weekday(), weeks=weeks - 1)
    rows = [row for row in _eligible_unique(sessions, use)
            if first_monday <= _day(row["day"]) <= through]
    output = []
    for offset in range(weeks):
        start = first_monday + timedelta(weeks=offset)
        end = start + timedelta(days=6)
        complete = end <= through
        entry = {"week_start": start.isoformat(), "week_end": end.isoformat(),
                 "complete_week": complete, "sports": {}}
        for sport in ("run", "ride"):
            group = [row for row in rows if row.get("modality") == sport and start <= _day(row["day"]) <= end]
            duration = sum(max(0, float(row.get("duration_seconds") or 0)) for row in group)
            covered = sum(max(0, float(row.get("coverage_seconds") or 0)) for row in group)
            ratio = covered / duration if duration else 0.0
            measured = bool(group) and all(row.get("aerobic_minutes") is not None for row in group)
            sufficient = complete and measured and ratio >= COVERAGE_REQUIRED
            reasons = []
            if not complete:
                reasons.append("partial calendar week")
            if not group:
                reasons.append("no eligible activities; completeness cannot be established")
            elif not measured:
                reasons.append("one or more activities lack comparable aerobic evidence")
            if group and ratio < COVERAGE_REQUIRED:
                reasons.append(f"stream coverage below {int(COVERAGE_REQUIRED * 100)}%")
            entry["sports"][sport] = {
                "activities": len(group), "duration_seconds": round(duration),
                "duration_minutes": round(duration / 60, 1), "covered_seconds": round(covered),
                "coverage_ratio": round(ratio, 3), "coverage_sufficient": sufficient,
                "steady_aerobic_minutes": round(sum(float(r["aerobic_minutes"]) for r in group), 1)
                if sufficient else None,
                "uncertainty": reasons,
            }
        output.append(entry)
    return {
        "version": VERSION, "stimulus_version": "stimulus-v1", "through": through.isoformat(),
        "use_boundary": use, "weeks": output,
        "units": {"duration_seconds": "seconds", "duration_minutes": "minutes",
                  "steady_aerobic_minutes": "minutes", "coverage_ratio": "covered seconds / duration seconds"},
        "limitations": [
            "Read-only retrospective description; it does not recommend or change training.",
            "Aerobic minutes are estimated from stimulus-v1 speed, power, or heart-rate bands.",
            "A week with no eligible activities is incomplete, not evidence of zero training.",
            "Restricted or unknown sources are excluded at the requested usage boundary.",
        ],
    }
