"""Capstone results (docs/capstone_plan.md, acceptance check 3): rebuild H1, H2 and the 18x400 check from stored data.

Run `python scripts/capstone_report.py --user <id>` (DB_PATH points at the database). Everything is worked out again
from the stored runs: Strava titles, descriptions and Relative Effort, and each run's saved pace series, read with the
frozen v13 detector and the leg load score. The output is summary numbers only (counts, medians, intervals), plus
simple SVG charts of them: no run ids, routes, streams or per-run rows. They're still private: Strava's terms cover
summaries too (docs/capstone_writeup.md). Every file is marked, and scripts/check_public_files.py refuses the mark.
"""

import json
import random
import statistics
from collections import defaultdict

from . import capstone_labels, legload, speed

FORWARD_FROM = "2026-12-02"      # H1 is confirmatory only on runs from this day on (Amendment 1)
TRACK_DAY, TRACK_REPS, TRACK_METRES = "2026-11-28", 18, 400
SHORT_INTENSE = ("strides", "hill_sprints", "short_reps", "track_reps")
H1_TYPES = SHORT_INTENSE
THRESHOLD = 0.85
SIMILAR = (0.5, 1.5)             # "similar length": an easy run within 0.5x to 1.5x the short-intense minutes range
BOOTSTRAP = 2000
MARKER = "PRIVATE-RESEARCH-" + "RESULT"     # what scripts/check_public_files.py looks for; split so this file isn't a match


def load_runs(db, user_id):
    """Strava runs with their label, Relative Effort, minutes and saved series (None when not read yet)."""
    speed.ensure(db)
    conn = db.connect()
    columns = {r[1] for r in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
    current = " AND COALESCE(strava_deleted_at, '') = ''" if "strava_deleted_at" in columns else ""
    linked = " OR (source = 'coros' AND COALESCE(strava_external_id, '') != '')" if "strava_external_id" in columns else ""
    raw = "COALESCE(NULLIF(strava_raw_json, '{}'), raw_json)" if "strava_raw_json" in columns else "raw_json"
    rows = conn.execute(
        f"SELECT external_id, title, workout_category, started_at, moving_time_seconds, suffer_score, {raw} AS raw_json "
        f"FROM trainer_imported_workouts WHERE user_id = ? AND (source = 'strava'{linked}) "
        f"AND workout_category LIKE 'run%'" + current + " ORDER BY started_at", (user_id,)).fetchall()
    series = {r["external_id"]: r["series"] for r in conn.execute(
        "SELECT external_id, series FROM tr_run_speed WHERE user_id = ? AND COALESCE(series, '') != ''",
        (user_id,)).fetchall()}
    runs = []
    for r in rows:
        label = capstone_labels.classify(dict(r))
        runs.append({"day": (r["started_at"] or "")[:10], "type": label["session_type"], "reps": label["reps"],
                     "rep_metres": label["rep_metres"], "minutes": (r["moving_time_seconds"] or 0) / 60,
                     "suffer": r["suffer_score"], "series": series.get(r["external_id"])})
    return runs


def score_runs(runs, easy_mps):
    """Adds "leg" (the legload.score_run result, or None) to each run."""
    for run in runs:
        try:
            run["leg"] = legload.score_run(run["series"], easy_mps) if run["series"] and easy_mps else None
        except Exception:    # an unreadable series counts as not read
            run["leg"] = None
    return runs


def _interval(rates_a, rates_b, seed=0):
    """Mean(a) - mean(b) with a 95% bootstrap interval (seeded, so the same data gives the same numbers)."""
    rng = random.Random(seed)
    diffs = sorted(statistics.fmean(rng.choices(rates_a, k=len(rates_a))) - statistics.fmean(rng.choices(rates_b, k=len(rates_b)))
                   for _ in range(BOOTSTRAP))
    return diffs[int(0.025 * BOOTSTRAP)], diffs[int(0.975 * BOOTSTRAP) - 1]


def counts_by_type(runs):
    out = defaultdict(int)
    for r in runs:
        out[r["type"]] += 1
    return dict(out)


def h1(runs, since=None):
    """Per-effort recall and precision of the detector against stated rep counts (strides, reps, sprints). Only runs with
    a stated count and a read series are used; `since` limits to runs from that day on."""
    used = [r for r in runs if r["type"] in H1_TYPES and r["reps"] and r["leg"] and (not since or r["day"] >= since)]
    stated = sum(r["reps"] for r in used)
    found = sum(r["leg"]["hard_efforts"] for r in used)
    matched = sum(min(r["reps"], r["leg"]["hard_efforts"]) for r in used)
    out = {"runs": len(used), "stated": stated, "detected": found, "matched": matched}
    if used and stated and found:
        out.update(recall=round(matched / stated, 3), precision=round(matched / found, 3))
        out["met"] = out["recall"] >= THRESHOLD and out["precision"] >= THRESHOLD
    else:
        out["met"] = None
        out["note"] = "no labelled runs with a stated count yet" if not used else "no efforts found"
    return out


def h2(runs):
    """Relative Effort per minute: short intense sessions against easy runs of similar length."""
    def rate(r):
        return r["suffer"] / r["minutes"] if r["minutes"] and r["suffer"] is not None else None
    short = [(r["minutes"], rate(r)) for r in runs if r["type"] in SHORT_INTENSE and rate(r) is not None]
    easy = [(r["minutes"], rate(r)) for r in runs if r["type"] == "easy" and rate(r) is not None]
    if short:
        lo, hi = min(m for m, _ in short) * SIMILAR[0], max(m for m, _ in short) * SIMILAR[1]
        easy = [(m, x) for m, x in easy if lo <= m <= hi]
    out = {"short_runs": len(short), "easy_runs": len(easy)}
    if len(short) < 3 or len(easy) < 3:
        return out | {"note": "needs at least 3 runs in each group"}
    a, b = [x for _, x in short], [x for _, x in easy]
    low, high = _interval(a, b)
    return out | {"short_per_min": round(statistics.median(a), 2), "easy_per_min": round(statistics.median(b), 2),
                  "difference": round(statistics.fmean(a) - statistics.fmean(b), 2),
                  "interval": [round(low, 2), round(high, 2)],
                  "underrated": high < 0 or (low <= 0 <= high and statistics.fmean(a) <= statistics.fmean(b))}


def track_check(runs):
    """Was the 18x400 session of Nov 28 flagged high? Leg load is compared with the earlier runs that had efforts."""
    sessions = [r for r in runs if r["day"] == TRACK_DAY and r["reps"] == TRACK_REPS and r["rep_metres"] == TRACK_METRES]
    if not sessions:
        return {"found": False}
    run = sessions[0]
    if not run["leg"]:
        return {"found": True, "read": False}
    before = [r["leg"]["leg_load"] for r in runs if r["day"] < TRACK_DAY and r["leg"] and r["leg"]["leg_load"] > 0][-8:]
    return {"found": True, "read": True, "reps_stated": TRACK_REPS, "efforts_found": run["leg"]["hard_efforts"],
            "leg_load": run["leg"]["leg_load"], "earlier_median": round(statistics.median(before), 1) if before else None,
            "high": legload.is_high(run["leg"]["leg_load"], before)}


def leg_load_by_type(runs):
    groups = defaultdict(list)
    for r in runs:
        if r["leg"]:
            groups[r["type"]].append(r["leg"]["leg_load"])
    return {k: {"runs": len(v), "median": round(statistics.median(v), 1)} for k, v in groups.items()}


def build(db, user_id, today=None):
    from . import capstone_v13
    easy = capstone_v13.easy_speed(db, user_id, today)
    runs = score_runs(load_runs(db, user_id), easy)
    return {"runs": len(runs), "read": sum(1 for r in runs if r["leg"]), "easy_mps": round(easy, 2) if easy else None,
            "labels": counts_by_type(runs), "h1_exploratory": h1(runs),
            "h1_confirmatory": h1(runs, FORWARD_FROM), "h2": h2(runs), "track_18x400": track_check(runs),
            "leg_load_by_type": leg_load_by_type(runs)}


def _bars(title, items, unit=""):
    """A plain SVG bar chart of (label, value) pairs."""
    top = max((v for _, v in items), default=0) or 1
    rows = "".join(
        f'<text x="8" y="{40 + i * 26 + 14}" font-size="12" fill="currentColor">{k}</text>'
        f'<rect x="150" y="{40 + i * 26}" width="{max(1, round(v / top * 300))}" height="18" fill="#4f7cac"/>'
        f'<text x="{156 + round(v / top * 300)}" y="{40 + i * 26 + 14}" font-size="12" fill="currentColor">{v}{unit}</text>'
        for i, (k, v) in enumerate(items))
    h = 50 + 26 * len(items)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="560" height="{h}" role="img" aria-label="{title}">'
            f'<text x="8" y="22" font-size="14" font-weight="bold" fill="currentColor">{title}</text>{rows}</svg>')


def charts(result):
    """{file name: svg} drawn from the summary numbers only."""
    out = {}
    if result["labels"]:
        out["labels.svg"] = _bars("Runs by session type", sorted(result["labels"].items()))
    if result["leg_load_by_type"]:
        out["leg_load.svg"] = _bars("Median leg load by session type",
                                    [(k, v["median"]) for k, v in sorted(result["leg_load_by_type"].items())])
    h = result["h2"]
    if "short_per_min" in h:
        out["relative_effort.svg"] = _bars("Median Relative Effort per minute",
                                           [("short intense", h["short_per_min"]), ("easy, similar length", h["easy_per_min"])])
    return out


def write(result, folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "results.json").write_text(json.dumps({**result, "marked": MARKER}, indent=2, sort_keys=True) + "\n")
    for name, svg in charts(result).items():
        (folder / name).write_text(f"{svg}\n<!-- {MARKER} -->\n")
