"""Sprint / Intensity Load Score v1 (docs/capstone_plan.md, "Score v1"): what a run's hard efforts add up to.

Input is the efforts the frozen v13 detector found (capstone_v13.find_efforts: {at, seconds, metres, avg_mps,
top_mps, kind}) and his easy speed. Rule-based, no model training. Output:

- hard efforts (6 s to 3 min), how many, total seconds, longest (peak effort length);
- leg load: each effort counts seconds x (how far above easy speed it ran)^2, so ten 20-second strides count for
  more than their few minutes suggest, and a harder effort counts more than a longer easy-ish one;
- a high-load flag when leg load is well above his own recent sessions;
- for a real run with heart rate, how little HR moved: heart-rate lag compensation. Short efforts end before HR
  catches up, so each effort's HR is read from 10 s before it starts to 30 s after it ends (hr_rise, hr_lag);
- for a real run, peak acceleration: the sharpest 3-second speed rise going into a hard effort (m/s per second), the
  push-off that GPS pace and Relative Effort both smooth away.

Leg load is descriptive. It is NOT validated against how his legs feel (the capstone dropped that claim), and the
weights below are set by hand and frozen: they are not fitted to Strava data.
"""

import statistics

from . import capstone_v13, speed

MIN_SECONDS, MAX_SECONDS = 6, 180
HIGH_RATIO = 1.5      # "high" = at least 1.5 x the middle of his recent sessions' leg load
HILL_PER_PERCENT = 0.03   # same rule as speed.py: an uphill effort runs this much harder per % of grade
SET_REST_SECONDS = 120   # efforts with at most this much rest between them are one set of repeated surges
FAST_RATIO = 1.3      # "sprint-grade": an effort at 1.3 x easy speed (flat-equivalent) or faster
ACCEL_SECONDS = 3     # acceleration is the speed rise over this many seconds
ACCEL_LEAD = 5        # look this many seconds before an effort starts, where the push-off begins
HR_BASE_SECONDS = 10  # resting-ish HR for an effort: the average over this many seconds before it starts
HR_LAG_WINDOW = 30    # HR keeps climbing this long after a short effort ends, so look this far past its end
MIN_HISTORY = 3       # needs this many recent sessions with efforts before it calls anything high


def flat_speed(effort):
    """The effort's speed on the flat: an uphill one (it has a "grade" in %, from speed.add_grades) is scaled by
    1 + 0.03 x grade, so a hill sprint isn't scored as a slow one. Downhill and unknown grades stay as run."""
    grade = effort.get("grade") or 0
    return effort["avg_mps"] * (1 + HILL_PER_PERCENT * grade if grade > 0 else 1)


def effort_load(effort, easy_mps):
    """Leg load of one effort: seconds x (flat-equivalent speed / easy speed - 1)^2. 0 when it wasn't faster than
    easy."""
    if not easy_mps or easy_mps <= 0:
        return 0.0
    excess = flat_speed(effort) / easy_mps - 1
    return effort["seconds"] * excess * excess if excess > 0 else 0.0


def longest_set(hard):
    """Most hard efforts in a row with at most 2 minutes of rest between them (repeated surges: 10 strides = 10)."""
    best = run = 0
    prev_end = None
    for e in sorted(hard, key=lambda e: e.get("at", 0)):
        run = run + 1 if prev_end is not None and e.get("at", 0) - prev_end <= SET_REST_SECONDS else 1
        best = max(best, run)
        prev_end = e.get("at", 0) + e["seconds"]
    return best


def fast_seconds(hard, easy_mps):
    """Seconds spent in efforts at sprint-grade speed (1.3 x easy speed or more, flat-equivalent): the time at
    the top end, apart from moderate hard efforts."""
    if not easy_mps or easy_mps <= 0:
        return 0
    return sum(e["seconds"] for e in hard if flat_speed(e) >= FAST_RATIO * easy_mps)


def peak_accel(hard, times, speeds):
    """Sharpest speed rise (m/s per second, over 3 s) from 5 s before each hard effort to its end; 0.0 when there
    is none (no efforts, no speed data or only slowing down). Uses the run's smoothed speed, so a single GPS jump
    doesn't count as a sprint start."""
    at = {t: v for t, v in zip(times or [], speeds or []) if v is not None}
    best = 0.0
    for e in hard:
        start = int(e.get("at", 0))
        for t in range(start - ACCEL_LEAD, start + int(e["seconds"]) - ACCEL_SECONDS + 1):
            if t in at and t + ACCEL_SECONDS in at:
                best = max(best, (at[t + ACCEL_SECONDS] - at[t]) / ACCEL_SECONDS)
    return round(best, 2)


def hr_response(hard, times, hr):
    """Heart-rate lag compensation: {"hr_rise", "hr_lag"} or None without heart rate. For each hard effort, HR is
    read over the effort plus 30 s after it (HR lags pace), against the average of the 10 s before it: hr_rise is
    the middle rise in beats per minute, hr_lag the middle seconds from the effort's start to that peak. A 20 s
    stride with a small hr_rise peaking after it ended is the case HR-based scores miss."""
    at = {t: h for t, h in zip(times or [], hr or []) if h}
    rises, lags = [], []
    for e in hard:
        start, end = int(e.get("at", 0)), int(e.get("at", 0) + e["seconds"])
        base = [at[t] for t in range(start - HR_BASE_SECONDS, start) if t in at]
        window = [(at[t], t) for t in range(start, end + HR_LAG_WINDOW + 1) if t in at]
        if not base or not window:
            continue
        peak, peak_t = max(window)
        rises.append(peak - sum(base) / len(base))
        lags.append(peak_t - start)
    if not rises:
        return None
    return {"hr_rise": round(statistics.median(rises), 1), "hr_lag": round(statistics.median(lags))}


def score(efforts, easy_mps):
    """{hard_efforts, hard_seconds, peak_seconds, fast_seconds, longest_set, leg_load} for one run (efforts outside 6 s to 3 min are left out:
    long tempo runs and races are endurance load, which Relative Effort already sees)."""
    hard = [e for e in efforts or [] if MIN_SECONDS <= e["seconds"] <= MAX_SECONDS]
    return {"hard_efforts": len(hard), "hard_seconds": sum(e["seconds"] for e in hard),
            "peak_seconds": max((e["seconds"] for e in hard), default=0),
            "fast_seconds": fast_seconds(hard, easy_mps), "longest_set": longest_set(hard),
            "leg_load": round(sum(effort_load(e, easy_mps) for e in hard), 1)}


def is_high(leg_load, recent_loads):
    """True when leg_load is at least 1.5 x the median of his recent sessions that had hard efforts (needs 3)."""
    past = [x for x in recent_loads if x and x > 0]
    return len(past) >= MIN_HISTORY and leg_load >= HIGH_RATIO * statistics.median(past)


def score_run(packed, easy_mps):
    """Leg load for a real run from its saved second-by-second series (speed.pack text): the frozen v13 detector
    finds the efforts, speed.add_grades gives each its grade from the run's elevation (none if the run has no
    elevation: those count as flat), then score() plus peak_accel and, with heart rate, hr_response. None when the run has no series."""
    series = speed.unpack(packed)
    if not series.get("t"):
        return None
    efforts, _ = capstone_v13.find_efforts(series["t"], series["v"], series["d"], easy_mps, series.get("laps"))
    speed.add_grades(efforts, series["t"], series["v"], series.get("a"))
    out = score(efforts, easy_mps)
    hard = [e for e in efforts if MIN_SECONDS <= e["seconds"] <= MAX_SECONDS]
    out["peak_accel"] = peak_accel(hard, series["t"], series["v"])
    got = hr_response(hard, series["t"], series.get("hr"))
    if got:
        out.update(got)
    return out


def week_scores(db, user_id, run_ids, easy_mps):
    """Leg load for a week's runs, for the weekly page: {"runs": {run id: score}, "leg_load", "hard_efforts",
    "hard_seconds"} (the week's totals). Runs with no saved series are left out; {} when easy speed is unknown."""
    if not run_ids or not easy_mps:
        return {}
    rows = db.connect().execute(
        f"SELECT external_id, series FROM tr_run_speed WHERE user_id = ? AND COALESCE(series, '') != '' "
        f"AND external_id IN ({', '.join('?' * len(run_ids))})", [user_id, *run_ids]).fetchall()
    runs = {}
    for r in rows:
        try:
            got = score_run(r["series"], easy_mps)
        except Exception as exc:   # one unreadable run shouldn't blank the page
            print(f"Warning: leg load for run {r['external_id']} failed: {exc}")
            continue
        if got:
            runs[r["external_id"]] = got
    return {"runs": runs, "leg_load": round(sum(s["leg_load"] for s in runs.values()), 1),
            "hard_efforts": sum(s["hard_efforts"] for s in runs.values()),
            "hard_seconds": sum(s["hard_seconds"] for s in runs.values())}


def relative_effort_gap(runs):
    """Where Strava's Relative Effort misses the stress (capstone H2, descriptive). runs: [{id, minutes,
    suffer_score, leg_load}] (suffer_score is Strava's Relative Effort). Returns {"runs": [...], "median_re_per_min",
    "median_leg_load"}; each run gets re_per_min and "missed": True when its leg load is above the middle of
    runs with efforts but its Relative Effort per minute is at or below the middle of all runs, i.e. Strava rates
    it like an easy run. Runs without minutes or a Relative Effort are left out; {} when fewer than 3 are left."""
    rows = [dict(r, re_per_min=round(r["suffer_score"] / r["minutes"], 2)) for r in runs or []
            if r.get("minutes") and r["minutes"] > 0 and r.get("suffer_score") is not None]
    if len(rows) < MIN_HISTORY:
        return {}
    med_re = statistics.median(r["re_per_min"] for r in rows)
    loads = [r["leg_load"] for r in rows if r.get("leg_load")]
    med_load = statistics.median(loads) if loads else 0
    for r in rows:
        r["missed"] = bool(r.get("leg_load") and r["leg_load"] > med_load and r["re_per_min"] <= med_re)
    return {"runs": rows, "median_re_per_min": med_re, "median_leg_load": med_load}


def week_relative_effort(db, user_id, leg):
    """The Relative Effort comparison for a week's page. leg: the week_scores result. Returns the relative_effort_gap
    result with each run's id, or {} when the week has too few runs with a Relative Effort."""
    if not leg or not leg.get("runs"):
        return {}
    ids = list(leg["runs"])
    rows = db.connect().execute(
        f"SELECT external_id, suffer_score, moving_time_seconds FROM trainer_imported_workouts WHERE user_id = ? "
        f"AND external_id IN ({', '.join('?' * len(ids))})", [user_id, *ids]).fetchall()
    runs = [{"id": r["external_id"], "minutes": (r["moving_time_seconds"] or 0) / 60, "suffer_score": r["suffer_score"],
             "leg_load": leg["runs"][r["external_id"]]["leg_load"]} for r in rows]
    return relative_effort_gap(runs)
