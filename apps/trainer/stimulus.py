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
import math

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


def _empty(modality, basis, reason, anchors):
    return {"version": VERSION, "modality": modality, "basis": basis, "estimated": True,
            "aerobic_minutes": None, "threshold_minutes": None, "severe_minutes": None,
            "neuromuscular_seconds": None, "coverage_seconds": 0,
            "missing": list(DIMENSIONS), "reason": reason, "anchors": anchors}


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
    primary_intervals = _intervals(times, primary)
    hr_intervals = _intervals(times, hrs)
    threshold = anchors.get("critical_speed" if modality == "run" else "critical_power")
    top = anchors.get("top_speed" if modality == "run" else "peak_power")
    if primary_intervals and threshold:
        basis = "speed" if modality == "run" else "power"
        seconds = dict.fromkeys(DIMENSIONS, 0.0)
        top_line = band["top_share"] * top if top else None
        for v, gap in primary_intervals:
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
                "coverage_seconds": round(sum(gap for _, gap in primary_intervals), 1),
                "missing": missing, "reason": "" if top_line else "no top-end anchor", "anchors": anchors}
    max_hr = anchors.get("max_hr")
    if hr_intervals and max_hr:
        seconds = dict.fromkeys(("aerobic", "threshold", "severe"), 0.0)
        for h, gap in hr_intervals:
            x = h / max_hr
            if x >= HR_BANDS["severe"]:
                seconds["severe"] += gap
            elif x >= HR_BANDS["threshold"]:
                seconds["threshold"] += gap
            elif x >= HR_BANDS["floor"]:
                seconds["aerobic"] += gap
        why = "no usable speed or power intervals" if not primary_intervals else "no threshold anchor"
        return {"version": VERSION, "modality": modality, "basis": "heart_rate", "estimated": True,
                "aerobic_minutes": round(seconds["aerobic"] / 60, 1),
                "threshold_minutes": round(seconds["threshold"] / 60, 1),
                "severe_minutes": round(seconds["severe"] / 60, 1),
                "neuromuscular_seconds": None, "missing": ["neuromuscular"],
                "coverage_seconds": round(sum(gap for _, gap in hr_intervals), 1),
                "reason": f"{why}: heart rate can't see short efforts", "anchors": anchors}
    if not primary_intervals and not hr_intervals:
        return _empty(modality, None, "no usable second-by-second intervals", anchors)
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
                entry[f"{dim}_covered_seconds"] = round(sum(
                    s.get("coverage_seconds", 0) for s in rows if s.get(key) is not None), 1)
            per[modality] = entry
        out["windows"][days] = per
    return out


def stored_history(db, user_id, today=None, races=None, windows=(7, 42)):
    """Run stimulus-v1 over already-stored run and ride streams, without fetching or saving anything.

    Anchors are recomputed from the measurements available on each session date. Run anchors use speed.py's
    26-week critical-speed model. Ride anchors use the best 20-minute and 5-second power seen in stored rides in
    the same 26-week window. Heart-rate fallback uses analysis.py's labelled working maximum. The returned session
    rows make missing coverage inspectable; ``history`` remains separated by modality and dimension.
    """
    from . import analysis, rides, speed, strava

    today = today or date.today()
    today = today if isinstance(today, date) else date.fromisoformat(str(today))
    longest = max(windows)
    first = today - timedelta(days=longest - 1)
    anchor_first = first - timedelta(weeks=speed.FIT_WEEKS)

    run_rows = speed._rows(db, user_id, anchor_first, today)
    speed.ensure(db)
    stored_runs = db.connect().execute(
        "SELECT external_id, day, series FROM tr_run_speed WHERE user_id = ? AND day BETWEEN ? AND ? ORDER BY day",
        (user_id, first.isoformat(), today.isoformat())).fetchall()

    rides.ensure(db)
    has_window_rides = db.connect().execute(
        "SELECT 1 FROM tr_ride_series WHERE user_id = ? AND day BETWEEN ? AND ? AND COALESCE(series, '') != '' LIMIT 1",
        (user_id, first.isoformat(), today.isoformat()),
    ).fetchone()
    if has_window_rides:
        stored_rides = db.connect().execute(
            "SELECT external_id, day, series FROM tr_ride_series WHERE user_id = ? AND day BETWEEN ? AND ? ORDER BY day",
            (user_id, anchor_first.isoformat(), today.isoformat())).fetchall()
        ride_series = [(date.fromisoformat(r["day"]), str(r["external_id"]), rides.unpack(r["series"]))
                       for r in stored_rides if r["series"]]
    else:
        ride_series = []

    strava.Sync(db)._conn()  # ensure the imported-workout columns analysis.py reads exist on fresh databases
    hr_rows = analysis._rows(db, user_id, date(today.year - 1, today.month, 1))
    max_hr, hr_evidence = analysis._max_hr_evidence(hr_rows)
    sessions = []
    for row in stored_runs:
        day = date.fromisoformat(row["day"])
        series = speed.unpack(row["series"])
        model = speed.model_at(run_rows, day, races=races)
        anchors = {"critical_speed": model["cs"], "top_speed": model["vmax"], "max_hr": max_hr,
                   "sources": {"critical_speed": "speed.model_at", "top_speed": "speed.model_at",
                               "max_hr": hr_evidence["source"]}}
        result = session("run", series.get("t"), speeds=series.get("v"), hrs=series.get("hr"), anchors=anchors)
        times = series.get("t") or []
        duration = max(times) - min(times) if len(times) > 1 else 0
        sessions.append(dict(result, day=day.isoformat(), session_id=str(row["external_id"]),
                             duration_seconds=round(duration, 1)))

    for day, external_id, series in ride_series:
        if day < first:
            continue
        available = [s for d, _, s in ride_series if day - timedelta(weeks=speed.FIT_WEEKS) < d <= day]
        critical = max((_ride_best(s, 1200) or 0 for s in available), default=0) or None
        peak = max((_ride_best(s, 5) or 0 for s in available), default=0) or None
        anchors = {"critical_power": critical, "peak_power": peak, "max_hr": max_hr,
                   "sources": {"critical_power": "rides.best_20_minute_power",
                               "peak_power": "rides.best_5_second_power", "max_hr": hr_evidence["source"]}}
        result = session("ride", series.get("t"), watts=series.get("w"), hrs=series.get("hr"), anchors=anchors)
        times = series.get("t") or []
        duration = max(times) - min(times) if len(times) > 1 else 0
        sessions.append(dict(result, day=day.isoformat(), session_id=external_id,
                             duration_seconds=round(duration, 1)))

    sessions.sort(key=lambda row: (row["day"], row["modality"]))
    return {"version": VERSION, "through": today.isoformat(), "sessions": sessions,
            "history": history(sessions, today, windows=windows)}


def stored_evaluation(db, user_id, today=None, races=None):
    """Pair stimulus-v1 dimensions with the existing load and frozen leg-load measures.

    This is a read-only descriptive comparison for Studio #146. It keeps modalities and stimulus dimensions
    separate, reports missing values, and makes no validation or outcome claim.
    """
    from . import analysis, legload, speed, strava

    result = stored_history(db, user_id, today=today, races=races)
    strava.Sync(db)._conn()
    rows = db.connect().execute(
        "SELECT external_id, moving_time_seconds, average_heartrate, max_heartrate, workout_category "
        "FROM trainer_imported_workouts WHERE user_id = ?", (user_id,)).fetchall()
    workouts = {str(r["external_id"]): dict(r) for r in rows}
    max_hr = analysis._max_hr(list(workouts.values()))
    run_series = {str(r["external_id"]): r for r in db.connect().execute(
        "SELECT external_id, day, series FROM tr_run_speed WHERE user_id = ?", (user_id,)).fetchall()}

    paired = []
    for item in result["sessions"]:
        row = workouts.get(item["session_id"])
        existing = round(analysis.load(row, max_hr), 2) if row else None
        leg = None
        if item["modality"] == "run" and item["session_id"] in run_series:
            saved = run_series[item["session_id"]]
            easy = speed.easy_speed(db, user_id, date.fromisoformat(saved["day"]))
            scored = legload.score_run(saved["series"], easy) if easy else None
            leg = scored["leg_load"] if scored else None
        paired.append({**item, "existing_load": existing, "leg_load": leg})

    keys = {"aerobic": "aerobic_minutes", "threshold": "threshold_minutes",
            "severe": "severe_minutes", "neuromuscular": "neuromuscular_seconds"}
    comparisons = {}
    for modality in BANDS:
        group = [r for r in paired if r["modality"] == modality]
        comparisons[modality] = {}
        for measure in ("existing_load", "leg_load"):
            if measure == "leg_load" and modality != "run":
                continue
            comparisons[modality][measure] = {
                dim: _association(group, key, measure) for dim, key in keys.items()}
    return {"version": VERSION, "through": result["through"], "descriptive_only": True,
            "sessions": paired, "comparisons": comparisons}


def _association(rows, stimulus_key, measure_key):
    pairs = [(float(r[stimulus_key]), float(r[measure_key])) for r in rows
             if r.get(stimulus_key) is not None and r.get(measure_key) is not None]
    if len(pairs) < 3:
        return {"sessions": len(pairs), "pearson_r": None}
    xs, ys = zip(*pairs)
    x_mean, y_mean = sum(xs) / len(xs), sum(ys) / len(ys)
    numerator = sum((x - x_mean) * (y - y_mean) for x, y in pairs)
    denominator = math.sqrt(sum((x - x_mean) ** 2 for x in xs) * sum((y - y_mean) ** 2 for y in ys))
    return {"sessions": len(pairs), "pearson_r": round(numerator / denominator, 3) if denominator else None}


def _ride_best(series, seconds):
    """Best time-weighted average over a complete power window; None when the stream is too short."""
    from bisect import bisect_left

    points = [(float(t), float(w)) for t, w in zip(series.get("t") or [], series.get("w") or []) if w is not None]
    if not points or points[-1][0] - points[0][0] < seconds:
        return None
    times = [p[0] for p in points]
    sums = [0.0]
    for _, watts in points:
        sums.append(sums[-1] + watts)
    best = 0.0
    for i, start in enumerate(times):
        if points[-1][0] < start + seconds:
            break
        end = bisect_left(times, start + seconds, lo=i + 1)
        best = max(best, (sums[end] - sums[i]) / (end - i))
    return round(best) if best else None
