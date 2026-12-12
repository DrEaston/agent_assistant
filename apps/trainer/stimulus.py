"""Training stimulus baseline, version stimulus-v1 (docs/training_stimulus_plan.md, Studio #146).

What a session asked of each system, worked out from its own second-by-second data and his own measured anchors,
for runs and rides, without any Strava-made score (Relative Effort, Fitness & Freshness):

- aerobic: minutes below threshold but above a walk or a soft pedal;
- threshold: minutes close to threshold (critical speed for runs, critical power for rides, as measured elsewhere);
- severe: minutes above threshold that aren't near his top end (for runs, speed.py's "D' used" already scores this
  domain; it's kept here only as time, so nothing is double counted);
- neuromuscular: seconds near his own top end (best 5 seconds), where the stimulus is speed and force, not heart.

Rules that keep it honest:

- Measured fitness and estimated load stay apart. Anchors (critical speed or power, top speed or peak power, max
  heart rate) are measured elsewhere and only read here; they come back under "anchors" with their source. Every
  stimulus number is an estimate and says so.
- No dimension is summed with another, and runs are never summed with rides: there is no single "load" here. The
  existing TRIMP-style load (analysis.load) is left as it is.
- Missing is not zero. Without speed or power, heart rate gives aerobic and threshold minutes but neuromuscular is
  None (heart rate can't see a 10-second sprint). Without any stream the session is all None, with a reason.
- Every band below is set by hand and frozen under VERSION; changing one means a new version, never a silent edit.
  None of it is validated against how he feels or performs.
"""

from datetime import date, timedelta

VERSION = "stimulus-v1"
MAX_GAP = 10           # a gap between samples counts at most this many seconds (pauses count as nothing done)
DIMENSIONS = ("aerobic", "threshold", "severe", "neuromuscular")

# Bands as a share of the threshold anchor (critical speed or critical power), per modality: the calibration.
BANDS = {
    "run": {"floor": 0.60, "threshold": 0.90, "severe": 1.05, "top_share": 0.85},
    "ride": {"floor": 0.45, "threshold": 0.88, "severe": 1.05, "top_share": 0.70},
}
# Heart-rate fallback, as a share of max heart rate (same for both modalities).
HR_BANDS = {"floor": 0.60, "threshold": 0.85, "severe": 0.92}


def _intervals(times, values):
    """(value, seconds) for each sample, the gap to the next sample capped at MAX_GAP; None values skipped."""
    out = []
    pts = list(zip(times or [], values or []))
    for (t, v), (t2, _) in zip(pts, pts[1:]):
        if v is None:
            continue
        gap = t2 - t
        if gap > 0:
            out.append((v, min(gap, MAX_GAP)))
    return out


def _has(values):
    return bool(values) and any(v for v in values if v is not None)


def _empty(modality, basis, reason, anchors):
    return {"version": VERSION, "modality": modality, "basis": basis, "estimated": True,
            "aerobic_minutes": None, "threshold_minutes": None, "severe_minutes": None,
            "neuromuscular_seconds": None, "missing": list(DIMENSIONS), "reason": reason, "anchors": anchors}


def session(modality, times, speeds=None, watts=None, hrs=None, anchors=None):
    """One session's stimulus. modality "run" or "ride". anchors: for a run {"critical_speed", "top_speed"} (m/s);
    for a ride {"critical_power", "peak_power"} (watts); either may add {"max_hr"}; each anchor may also carry a
    "source" in anchors["sources"]. Returns minutes per dimension (None where it can't be measured), the basis
    used ("speed", "power" or "heart_rate"), what's missing and why."""
    anchors = dict(anchors or {})
    if modality not in BANDS:
        raise ValueError(f"unknown modality {modality!r}")
    band = BANDS[modality]
    primary = speeds if modality == "run" else watts
    threshold = anchors.get("critical_speed" if modality == "run" else "critical_power")
    top = anchors.get("top_speed" if modality == "run" else "peak_power")
    if _has(primary) and threshold:
        basis = "speed" if modality == "run" else "power"
        seconds = dict.fromkeys(DIMENSIONS, 0.0)
        top_line = band["top_share"] * top if top else None
        for v, gap in _intervals(times, primary):
            x = v / threshold
            if top_line and v >= top_line:
                seconds["neuromuscular"] += gap
            elif x >= band["severe"]:
                seconds["severe"] += gap
            elif x >= band["threshold"]:
                seconds["threshold"] += gap
            elif x >= band["floor"]:
                seconds["aerobic"] += gap
        missing = [] if top_line else ["neuromuscular"]
        return {"version": VERSION, "modality": modality, "basis": basis, "estimated": True,
                "aerobic_minutes": round(seconds["aerobic"] / 60, 1),
                "threshold_minutes": round(seconds["threshold"] / 60, 1),
                "severe_minutes": round(seconds["severe"] / 60, 1),
                "neuromuscular_seconds": round(seconds["neuromuscular"]) if top_line else None,
                "missing": missing, "reason": "" if top_line else "no top-end anchor", "anchors": anchors}
    max_hr = anchors.get("max_hr")
    if _has(hrs) and max_hr:
        seconds = dict.fromkeys(("aerobic", "threshold", "severe"), 0.0)
        for h, gap in _intervals(times, hrs):
            x = h / max_hr
            if x >= HR_BANDS["severe"]:
                seconds["severe"] += gap
            elif x >= HR_BANDS["threshold"]:
                seconds["threshold"] += gap
            elif x >= HR_BANDS["floor"]:
                seconds["aerobic"] += gap
        why = "no speed or power" if not _has(primary) else "no threshold anchor"
        return {"version": VERSION, "modality": modality, "basis": "heart_rate", "estimated": True,
                "aerobic_minutes": round(seconds["aerobic"] / 60, 1),
                "threshold_minutes": round(seconds["threshold"] / 60, 1),
                "severe_minutes": round(seconds["severe"] / 60, 1),
                "neuromuscular_seconds": None, "missing": ["neuromuscular"],
                "reason": f"{why}: heart rate can't see short efforts", "anchors": anchors}
    if not _has(primary) and not _has(hrs):
        return _empty(modality, None, "no second-by-second data", anchors)
    return _empty(modality, None, "no anchor to measure against", anchors)


def history(sessions, today, windows=(7, 42)):
    """Rolling stimulus per modality and dimension, never summed across either.

    sessions: [{"day": "YYYY-MM-DD", **session(...)}]. For each window (days up to and including today) and each
    modality: the total of each dimension over sessions that measured it, and how many sessions in the window
    couldn't (so a week of heart-rate-only rides reads as "unknown", not as no sprinting).
    {"version", "estimated": True, "windows": {7: {"run": {...}, "ride": {...}}, 42: {...}}}"""
    today = today if isinstance(today, date) else date.fromisoformat(str(today))
    out = {"version": VERSION, "estimated": True, "windows": {}}
    keys = {"aerobic": "aerobic_minutes", "threshold": "threshold_minutes", "severe": "severe_minutes",
            "neuromuscular": "neuromuscular_seconds"}
    for days in windows:
        first = today - timedelta(days=days - 1)
        per = {}
        for modality in BANDS:
            rows = [s for s in sessions if s.get("modality") == modality
                    and first <= date.fromisoformat(str(s["day"])[:10]) <= today]
            entry = {"sessions": len(rows)}
            for dim, key in keys.items():
                measured = [s[key] for s in rows if s.get(key) is not None]
                entry[key] = round(sum(measured), 1) if measured else None
                entry[f"{dim}_unmeasured_sessions"] = len(rows) - len(measured)
            per[modality] = entry
        out["windows"][days] = per
    return out
