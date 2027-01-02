"""Speed work, from Strava's second-by-second data on each run (docs/trainer_analysis_plan.md, Speed).

Strava's summary only has a run's average and its single fastest moment, so strides and short reps were invisible,
and its heart-rate-based effort score barely sees a 28-second 200 (heart rate hasn't caught up before it's over).
Each run's streams (time, speed, distance, heart rate, route: one extra Strava request per run) are read once and
kept compactly (zlib + base64 in tr_run_speed.series), so everything below can be worked out again without asking
Strava. From them:

- fast stretches: running well above his easy pace (max(1.35 x easy, easy + 1 m/s), easy being the middle of the
  slower half of his runs), 6 s to 40 min, each with its distance, time and best 5 seconds, named by length: a stride
  (under 150 m), a standard rep (200 ... mile), 3K / 5K / 10K, a "tempo" (8 min or more) or "rep". Measuring against
  his easy pace, not the run's own average, is what finds races and threshold reps (a race's average is race pace);
- the run's best efforts at 400 m to 5K: the fastest steady stretch of each distance (no stop or jog inside it: a
  "best mile" made of 400s and their recoveries isn't a mile effort and would drag critical speed down);
- the same for every length of time from 2 minutes to 2 hours (best_by_time): the metres of the fastest steady
  stretch lasting that long, whatever distance it was. So a 4.5-mile tempo or a 10K race inside any run is found
  without naming distances;
- its best 5 seconds (his top speed);
- a speed histogram: seconds and metres in each 0.05 m/s band above 3 m/s (the metres keep each band's exact speed). Scores that depend on his current critical speed
  are worked out from this, so when critical speed changes nothing has to be read from Strava again.

The measures (all estimates, labelled so on the page):

- critical speed (CS) and D' from the critical speed model (Monod & Scherrer; Jones & Vanhatalo), worked out by
  itself from his runs in the 26 weeks up to that week. Only hard efforts count (at least 1.45 x his usual easy
  speed): the fastest stretch of an easy run is that run's best, not an all-out effort. His best long effort (10-40 min, e.g. a 5K race; a run within
  1% of a standard distance counts as it, since GPS often measures a 5K as 4,997 m) and, when he has one that's hard
  enough, a short one (2-7 min). Two efforts: CS and D' from both. Only the long one (the usual case: training rarely
  has a 3-minute all-out effort): D' is taken as a typical 150 m and CS follows from the long effort. Race times
  entered on Usual week are used too, as an override. Efforts of any length count (best_by_time). Longer than 40
  minutes (a half marathon) is beyond the model, so those are converted to a 40-minute equivalent with Riegel's
  race-time formula (T2 = T1 x (D2/D1)^1.06) as a backup. The "hard" check eases a little for long efforts, since
  nobody holds their 10-minute pace for an hour (HARD x (20 min / t)^0.06 past 20 minutes).
  CS is the fastest pace he could hold for a long time; D' is the metres he can run "above" it before he's spent;
- speed work: D' used, sum of (speed - CS) x seconds over everything faster than CS, in metres and in "tanks"
  (multiples of his D'). The plain two-parameter model: it's least certain for near-sprint efforts, and the published
  corrections disagree, so none is applied;
- top-speed running: metres run at 90% or more of his top speed (best 5 s in the same 26 weeks): the leg-stress side
  (weekly high-speed distance is linked to hamstring injuries in team-sport research);
- stride speed: the middle of a week's strides' best-5-second speeds: the same relaxed-fast effort each time.

Planned strides that day are ticked when strides are found.
"""

import base64
from bisect import bisect_left, bisect_right
import json
import math
import statistics
import zlib
from datetime import date, timedelta
from .clock import today as local_today

VERSION = 16                        # bump when the summary changes: older rows are read again
                                    # (12: Strava runs use his watch laps too; 13: auto-lap splits joined;
                                    # 14: each rep's grade; 15: delayed altitude; 16: turns past the lap line)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tr_run_speed (
        user_id INTEGER NOT NULL, external_id TEXT NOT NULL, day TEXT NOT NULL, version INTEGER DEFAULT 0,
        strides INTEGER DEFAULT 0, efforts_json TEXT DEFAULT '[]', stride_mps REAL, usual_mps REAL, best5_mps REAL,
        hist_json TEXT DEFAULT '{}', bests_json TEXT DEFAULT '{}', checked_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, external_id))""",
    "CREATE INDEX IF NOT EXISTS idx_tr_run_speed_user_day ON tr_run_speed (user_id, day)",
)
MIN_SECONDS, MAX_SECONDS = 6, 2400  # a stride is ~15-30 s; up to 40 minutes (a 10K race)
MERGE_GAP = 3                       # a moment below the line inside one burst (GPS wobble) doesn't split it;
MERGE_SHARE = 0.05                  # in a long effort, a dip up to 5% of its length so far (a turn) doesn't either
FAST_RATIO, FAST_PLUS = 1.35, 1.0   # fast running: above max(1.35 x easy speed, easy + 1 m/s)
STRIDE_TOP = 1.6                    # a short burst is a stride only if its best 5 s reach 1.6 x easy speed (about
                                    # threshold pace): an easy run's 6:58/mi surge isn't a stride
WINDOW = 5                          # top speed = best 5 seconds
STRIDE_METRES = 150
STANDARD = (200, 300, 400, 600, 800, 1000, 1200, 1609)
RACES = (3000, 5000, 10000)
NAMES = {1000: "1K", 1609: "mile", 3000: "3K", 5000: "5K", 10000: "10K"}
BEST_DISTANCES = (400, 800, 1000, 1609, 3000, 5000)
# Best steady stretch for each of these lengths of time (seconds): short ones (2-7 min) and long ones (10-40 min) feed
# critical speed directly; longer ones (to 2 h) through Riegel's formula.
DURATIONS = (120, 180, 240, 300, 360, 420) + tuple(range(600, 2401, 120)) + (3000, 3600, 4800, 6000, 7200)
BIN = 5                             # best_by_time works on 5-second steps
MAX_MPS = 9.0                       # faster than this in a 5-second step is a GPS jump, not running
HIST_FROM = 3.0                     # m/s: the histogram starts here (slower running never counts as speed work)
FIT_WEEKS = 26                      # critical speed and top speed come from this many weeks of best efforts
# Speed fitness = his average weekly speed load (speed points) over the 4 weeks before this one: the speed work his
# legs are used to. Speed load this week is read against it, and the safe limit is 1.5 x speed fitness: the
# acute:chronic workload ratio's usual risk line (Gabbett 2016; it's debated, a guide). It was 2 for a while (Nov 28,
# 2026); Curtis set it back to 1.5 on Dec 3, 2026.
CHRONIC_WEEKS, RATIO = 4, 1.5
FLOOR_ADVANTAGE = 2                 # the limit never drops below 2 x his speed advantage (D'): strides after a quiet
                                    # month are fine
EASING, HOLDING = 0.8, 1.2          # this week / speed fitness: under 0.8 easing off, up to 1.2 holding, then building
FLOOR_NEAR_TOP = 500                # top-speed running line never below 500 m
WELL_OVER = 1.5                     # "well over" from 1.5 x the safe limit; below that "a little over" (Curtis: his
                                    # 5K race week, 1.4x, wasn't that hard)
LOOKBACK_WEEKS = 52 * 10            # older runs are read back this far: all his history (Strava from Dec 2022), so
                                    # an old run's threshold pace comes from the 26 weeks before it (was 52: a 2024
                                    # run had none). Newest first, so recent weeks are never held up.
METERS_PER_MILE = 1609.344


COLUMNS = (("version", "INTEGER DEFAULT 0"), ("efforts_json", "TEXT DEFAULT '[]'"), ("best5_mps", "REAL"),
           ("hist_json", "TEXT DEFAULT '{}'"), ("bests_json", "TEXT DEFAULT '{}'"), ("series", "TEXT DEFAULT ''"),
           ("durs_json", "TEXT DEFAULT '{}'"), ("alt_read", "INTEGER DEFAULT 0"),
           ("net_elevation_m", "REAL"), ("net_grade_pct", "REAL"),
           ("pace_fit_policy", "TEXT DEFAULT 'auto'"), ("grade_overrides_json", "TEXT DEFAULT '{}'"))
# alt_read: its kept series was read with elevation (Strava's altitude stream, or the FIT file's), even if the run had
# none (a treadmill). Runs with fast stretches read before that are read from Strava once more (_waiting).


def ensure(db):
    conn = db.connect()
    for statement in SCHEMA:
        conn.execute(statement)
    have = {r[1] for r in conn.execute("PRAGMA table_info(tr_run_speed)").fetchall()}
    for name, kind in COLUMNS:  # additive: a table made by an earlier version gets the new columns
        if name not in have:
            conn.execute(f"ALTER TABLE tr_run_speed ADD COLUMN {name} {kind}")
    conn.commit()
    if not getattr(db, "_speed_series_storage_ready", False):
        try:
            migrate_series_storage(db)
            db._speed_series_storage_ready = True
        except Exception as exc:
            # Compression is an optimization. A busy database must not keep Trainer from starting;
            # the next process will safely resume the idempotent migration.
            print(f"Warning: couldn't migrate Trainer run series storage: {exc}")
    return conn


def pace(mps):
    """m/s -> "m:ss" per mile."""
    if not mps:
        return ""
    seconds = round(METERS_PER_MILE / mps)
    return f"{seconds // 60}:{seconds % 60:02d}"


def clock(seconds):
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds >= 60 else f"{seconds} s"


# ---------------------------------------------------------------- one run


def _samples(times, speeds, dists=None):
    out = []
    for i, (t, v) in enumerate(zip(times or [], speeds or [])):
        if t is None or v is None:
            continue
        d = dists[i] if dists and i < len(dists) and dists[i] is not None else None
        out.append((float(t), float(v), None if d is None else float(d)))
    return out


def _best_window(points):
    """Best average speed over samples starting within WINDOW seconds of each start (at least 3 of them). One pass:
    the window's end only moves forward (points are in time order)."""
    best, j, total = 0.0, 0, 0.0
    for i, (start, _) in enumerate(points):
        if j < i:
            j, total = i, 0.0
        while j < len(points) and points[j][0] < start + WINDOW:
            total += points[j][1]
            j += 1
        if j - i >= 3:
            best = max(best, total / (j - i))
        total -= points[i][1]
    return best


def label(metres, seconds=0, run_metres=0):
    """What a fast stretch was. A race distance (3K, 5K, 10K) only when the stretch is most of the run (he records
    races as their own activity) and within 1% of it: his watch's distance is trusted, so a "5K" that reads 3.0 miles
    was a short course and is a "hard run" of its own length. A 5 km tempo inside a longer run is a tempo."""
    if metres < STRIDE_METRES:
        return "stride"
    race = min(RACES, key=lambda d: abs(d - metres))
    if metres >= 0.85 * run_metres and seconds >= 480:
        return NAMES[race] if abs(race - metres) <= race * 0.01 else "hard run"
    near = min(STANDARD, key=lambda d: abs(d - metres))
    if abs(near - metres) <= near * 0.10:   # 10%: watch GPS reads a track 200 as up to ~216 m (his 200s on Nov 28,
                                             # watch laps); a 224 m rep is still "220 m", not a slow-looking "200"
        return NAMES.get(near, str(near))
    return "tempo" if seconds >= 480 else "rep"


def find_efforts(times, speeds, dists=None, easy=None, laps=None):
    """([{at, seconds, metres, avg_mps, top_mps, kind}], usual m/s) for each fast stretch in a run.

    Usual speed is the run's median while moving. A stretch is time above max(1.35 x easy, easy + 1 m/s), `easy`
    being his easy speed across runs (the run's own usual when it isn't known yet), lasting MIN_SECONDS to
    MAX_SECONDS. Distance comes from the distance stream when there is one.

    Laps he pressed on his watch (COROS runs: [{start, seconds, metres}]) are the truth where they exist: a lap run
    faster than the line is a rep with the watch's own time and distance, and fast stretches found inside it are
    dropped. Stretches outside fast laps (strides) are still found from speed."""
    samples = _samples(times, speeds, dists)
    moving = [v for _, v, _ in samples if v > 1.0]
    if len(moving) < 60:
        return [], None
    usual = statistics.median(moving)
    base = easy or usual
    line = max(base * FAST_RATIO, base + FAST_PLUS)
    known = [d for _, _, d in samples if d is not None]
    run_metres = (known[-1] - known[0]) if len(known) > 1 else 0
    bursts, current = [], None
    for t, v, d in samples:
        if v >= line:
            if current and t - current["end"] <= max(MERGE_GAP, MERGE_SHARE * (current["end"] - current["start"])):
                current["end"], current["last_d"] = t, d
                current["points"].append((t, v))
                current["samples"].append((t, v, d))
            else:
                current = {"start": t, "end": t, "first_d": d, "last_d": d, "points": [(t, v)], "samples": [(t, v, d)]}
                bursts.append(current)
    found = []
    for b in bursts:
        _trim(b)
        seconds = b["end"] - b["start"] + 1
        if not (MIN_SECONDS <= seconds <= MAX_SECONDS) or len(b["points"]) < 4:
            continue
        if b["first_d"] is not None and b["last_d"] is not None and b["last_d"] > b["first_d"]:
            avg = sum(v for _, v in b["points"]) / len(b["points"])
            metres = b["last_d"] - b["first_d"] + avg  # the first second's distance too
        else:
            metres = sum(v for _, v in b["points"]) * seconds / len(b["points"])
        top = _best_window(b["points"]) or max(v for _, v in b["points"])
        if metres < STRIDE_METRES and top < STRIDE_TOP * base:
            continue  # a surge in an easy run, not a stride
        found.append({"at": int(b["start"]), "seconds": int(seconds), "metres": round(metres),
                      "avg_mps": round(metres / seconds, 2), "top_mps": round(top, 2),
                      "kind": label(metres, seconds, run_metres)})
    if laps:
        from_laps = lap_efforts(laps, samples, line, run_metres)
        if from_laps:
            inside = lambda e: any(l["at"] - 5 <= e["at"] + e["seconds"] / 2 <= l["at"] + l["seconds"] + 5
                                   for l in from_laps)
            found = sorted([e for e in found if not inside(e)] + from_laps, key=lambda e: e["at"])
    return found, round(usual, 2)


AUTO_LAPS = (1609.34, 1000.0)   # the watch's auto-lap distances (a mile, a kilometre)
AUTO_TAIL_SECONDS = 15          # a lap he pressed this soon after an auto-lap finishes the same rep


def join_auto_laps(laps):
    """His watch auto-laps at 1 mile, then he presses lap a few seconds later where the rep really ends (on Nov 4,
    2026, 4 x 1600: "1 mile" auto-laps at 5:53-5:54, then 5-7 s laps; the reps were 5:58-6:01). Join each such pair
    into one lap. Nothing else is changed."""
    out, i = [], 0
    while i < len(laps):
        lap = dict(laps[i])
        nxt = laps[i + 1] if i + 1 < len(laps) else None
        if (nxt and any(abs((lap.get("metres") or 0) - auto) < 0.6 for auto in AUTO_LAPS)
                and 0 < (nxt.get("seconds") or 0) <= AUTO_TAIL_SECONDS):
            lap["seconds"] = (lap.get("seconds") or 0) + nxt["seconds"]
            lap["metres"] = (lap.get("metres") or 0) + (nxt.get("metres") or 0)
            i += 1
        out.append(lap)
        i += 1
    return out


def lap_efforts(laps, samples, line, run_metres):
    """Fast laps from his watch as efforts: the watch's time and distance, top speed from the samples inside."""
    out = []
    for lap in join_auto_laps(laps):
        seconds, metres, start = lap.get("seconds") or 0, lap.get("metres") or 0, lap.get("start") or 0
        if not (MIN_SECONDS <= seconds <= MAX_SECONDS) or not metres or metres / seconds < line:
            continue
        points = [(t, v) for t, v, _ in samples if start <= t < start + seconds]
        top = (_best_window(points) if len(points) >= 3 else None) or metres / seconds
        out.append({"at": int(start), "seconds": round(seconds), "metres": round(metres),
                    "avg_mps": round(metres / seconds, 2), "top_mps": round(top, 2),
                    "kind": label(metres, seconds, run_metres), "lap": True})
    return out


EDGE = 0.8    # a stretch starts and ends where he's within 80% of its usual speed: the slowing down after it
              # (above the fast line but well below rep pace) isn't part of the rep. Curtis's 200s, 33-34 s on his
              # watch, read 36-37 s before this; on a simulated rep this lands on the watch time.


def _trim(burst):
    """Drop the build-up and the slow-down at a stretch's ends (below EDGE x its median speed)."""
    samples = burst["samples"]
    if len(samples) < 6:
        return
    floor = EDGE * statistics.median(v for _, v, _ in samples)
    a, b = 0, len(samples) - 1
    while a < b and samples[a][1] < floor:
        a += 1
    while b > a and samples[b][1] < floor:
        b -= 1
    kept = samples[a:b + 1]
    burst["start"], burst["end"] = kept[0][0], kept[-1][0]
    burst["first_d"], burst["last_d"] = kept[0][2], kept[-1][2]
    burst["points"] = [(t, v) for t, v, _ in kept]


STEADY = 0.75  # a best effort's slowest 15 seconds must be at least 75% of its average speed (no jog or stop inside;
STEADY_SECONDS = 15  # a few slow seconds at a turn or a water stop are fine)


def _rolling(times, speeds, seconds=STEADY_SECONDS):
    """Average speed over the `seconds` before each sample (None where there's no speed)."""
    out, window, total = [], [], 0.0
    for t, v in zip(times, speeds):
        if v is None:
            out.append(None)
            continue
        window.append((t, v))
        total += v
        while window and window[0][0] <= t - seconds:
            total -= window.pop(0)[1]
        out.append(total / len(window))
    return out


def best_efforts(times, dists, speeds=None):
    """{metres: seconds} for the fastest steady stretch of each BEST_DISTANCES distance in the run."""
    rows = [(float(t), float(d), None if v is None else float(v))
            for t, d, v in zip(times or [], dists or [], speeds or [None] * len(times or []))
            if t is not None and d is not None]
    points = [(t, d) for t, d, _ in rows]
    vs = _rolling([t for t, _, _ in rows], [v for _, _, v in rows])  # 15-second averages, for the steady check
    out = {}
    if len(points) < 2:
        return out
    from collections import deque
    for target in BEST_DISTANCES:
        if points[-1][1] - points[0][1] < target:
            break
        # low: indices in [settled, j] with rising 15 s speeds (a sliding minimum). `settled` is 15 s into the
        # window, so the average there doesn't reach back to before the effort (a jog, a standing start).
        best, j, low, settled = None, 0, deque(), 0
        for i in range(len(points)):
            while settled < len(points) and points[settled][0] < points[i][0] + STEADY_SECONDS:
                settled += 1
            while low and low[0] < settled:
                low.popleft()
            while j < len(points) and points[j][1] - points[i][1] < target:
                if vs[j] is not None:
                    while low and vs[low[-1]] >= vs[j]:
                        low.pop()
                    low.append(j)
                j += 1
            if j == len(points):
                break
            span = points[j][0] - points[i][0]
            if speeds and low and span and vs[low[0]] < STEADY * target / span:
                continue  # a jog or a stop inside: not one steady effort
            # time to cover exactly `target` from point i, interpolating inside the last step
            (t0, d0), (t1, d1) = points[j - 1], points[j]
            need = points[i][1] + target
            at = t1 if d1 == d0 else t0 + (t1 - t0) * (need - d0) / (d1 - d0)
            took = at - points[i][0]
            if best is None or took < best:
                best = took
        if best:
            out[str(target)] = round(best, 1)
    # A race GPS measured a touch short (5K as 4,997 m): the whole run counts as that distance, time scaled up.
    total = points[-1][1] - points[0][1]
    for target in BEST_DISTANCES:
        if str(target) not in out and 0.99 * target <= total <= 1.01 * target:
            took = (points[-1][0] - points[0][0]) * target / total
            settled = [v for (t, _), v in zip(points, vs)
                       if points[0][0] + 30 <= t <= points[-1][0] - 5 and v is not None]
            if speeds and settled and min(settled) < STEADY * target / took:
                continue
            out[str(target)] = round(took, 1)
    return out


def best_by_time(times, dists, durations=DURATIONS):
    """{seconds: metres} for the fastest steady stretch lasting each of `durations` (no jog or stop inside: its
    slowest 15 seconds, after the first 15, at least STEADY of its average). Works on 5-second steps."""
    rows = [(float(t), float(d)) for t, d in zip(times or [], dists or []) if t is not None and d is not None]
    if len(rows) < 2 or rows[-1][0] - rows[0][0] < durations[0]:
        return {}
    # distance at every 5-second mark, then metres per step (GPS jumps capped)
    t0, marks, k = rows[0][0], [], 0
    end = rows[-1][0]
    at = t0
    while at <= end:
        while k + 1 < len(rows) and rows[k + 1][0] < at:
            k += 1
        (ta, da), (tb, db) = rows[k], rows[min(k + 1, len(rows) - 1)]
        marks.append(da if tb == ta else da + (db - da) * min(1.0, max(0.0, (at - ta) / (tb - ta))))
        at += BIN
    steps = [min(max(b - a, 0.0), MAX_MPS * BIN) for a, b in zip(marks, marks[1:])]
    n = len(steps)
    if not n:
        return {}
    prefix = [0.0]
    for s in steps:
        prefix.append(prefix[-1] + s)
    per = STEADY_SECONDS // BIN  # steps in 15 seconds
    rolling = [(prefix[i + 1] - prefix[max(0, i + 1 - per)]) / (BIN * min(per, i + 1)) for i in range(n)]
    from collections import deque
    out = {}
    for seconds in durations:
        w = seconds // BIN
        if w > n:
            break
        best, low = None, deque()
        # window i..i+w-1; the steady check looks at rolling speeds from i+per-1 (15 s in) to i+w-1
        for j in range(n):
            while low and rolling[low[-1]] >= rolling[j]:
                low.pop()
            low.append(j)
            i = j - w + 1
            if i < 0:
                continue
            while low[0] < i + per - 1:
                low.popleft()
            metres = prefix[j + 1] - prefix[i]
            if (best is None or metres > best) and rolling[low[0]] >= STEADY * metres / seconds:
                best = metres
        if best:
            out[str(seconds)] = round(best, 1)
    return out


def histogram(times, speeds):
    """{band: [seconds, metres]} in each 0.05 m/s band from HIST_FROM up (band = speed x 20, rounded down). The
    metres keep the band's exact average speed, so scores near critical speed aren't thrown off by the banding. A gap
    in the recording (paused watch) counts at most 2 seconds."""
    samples = _samples(times, speeds)
    hist = {}
    for (t, v, _), (t_next, _, _) in zip(samples, samples[1:]):
        if v < HIST_FROM:
            continue
        dt = min(t_next - t, 2.0)
        band = hist.setdefault(str(int(v * 20)), [0.0, 0.0])
        band[0] += dt
        band[1] += v * dt
    return {k: [round(s, 1), round(m, 1)] for k, (s, m) in hist.items()}


def top_speed(times, speeds):
    """Best 5 seconds of the whole run (m/s)."""
    samples = _samples(times, speeds)
    best = _best_window([(t, v) for t, v, _ in samples])
    return round(best, 2) if best else None


def stride_speed(efforts):
    """The run's stride speed: the middle of its strides' top speeds (m/s), or None without strides."""
    tops = [e["top_mps"] for e in efforts if e["kind"] == "stride"]
    return round(statistics.median(tops), 2) if tops else None


def _rest(gap):
    return f"{round(gap)} s rest" if gap < 120 else f"{clock(gap)} rest"


def groups(efforts):
    """Fast stretches in order, runs of the same kind together: [{kind, items, rest (seconds, or None)}]."""
    out = []
    for e in efforts:
        if (out and out[-1]["kind"] == e["kind"]
                and out[-1]["items"][0].get("segment_id") == e.get("segment_id")):
            out[-1]["items"].append(e)
        else:
            out.append({"kind": e["kind"], "items": [e]})
    for g in out:
        items = g["items"]
        gaps = [a["rest"] if a.get("manual") else b["at"] - (a["at"] + a["seconds"])
                for a, b in zip(items, items[1:])]
        g["rest"] = statistics.median(gaps) if gaps else None
    return out


def describe(group):
    """One group as he'd write it: "18 × 400 avg 1:22, 30 s rest", "5K in 17:52", "5 strides (4:58/mi)"."""
    kind, items, n = group["kind"], group["items"], len(group["items"])
    rest = f", {_rest(group['rest'])}" if group["rest"] is not None else ""
    if kind == "stride":
        return f"{n} stride{'s' if n != 1 else ''} ({pace(statistics.median(e['top_mps'] for e in items))}/mi)"
    if kind in ("3K", "5K", "10K"):  # within 1% of the distance (GPS): its time at the full distance, as Strava does
        target = {"3K": 3000, "5K": 5000, "10K": 10000}[kind]
        return "; ".join(f"{kind} in {clock(e['seconds'] * target / e['metres'])}" for e in items)
    if kind == "hard run":
        return "; ".join(f"{distance_name(e['metres'])} in {clock(e['seconds'])} ({pace(e['avg_mps'])}/mi)"
                         for e in items)
    if kind == "tempo":
        return "; ".join(f"tempo {e['metres'] / METERS_PER_MILE:.1f} mi at {pace(e['avg_mps'])}/mi" for e in items)
    if kind == "rep":
        metres = round(statistics.median(e["metres"] for e in items), -1)
        speed = sum(e["metres"] for e in items) / sum(e["seconds"] for e in items)
        if n == 1:
            return f"{int(metres)} m at {pace(speed)}/mi"
        return f"{n} × {int(metres)} m at {pace(speed)}/mi{rest}"
    avg = sum(e["seconds"] for e in items) / n
    distance = kind if kind in ("1K", "mile") else kind  # "400", "mile"
    if n == 1:
        return f"{distance} in {clock(avg)}"
    return f"{n} × {distance} avg {clock(avg)}{rest}"


def summary(efforts):
    """Short words for a run's fast stretches, in order: "18 × 400 avg 1:22, 30 s rest; 5 strides (4:58/mi)"."""
    return "; ".join(describe(g) for g in groups(efforts))


# ---------------------------------------------------------------- the model


def fit_critical_speed(bests):
    """(CS m/s, D' m) from {metres: seconds} best efforts lasting 2-20 minutes (least squares on d = CS·t + D'),
    or (None, None) when there aren't two usable efforts or the fit isn't believable."""
    points = [(t, float(d)) for d, t in bests.items() if t and 120 <= t <= 2400]
    if len({d for _, d in points}) < 2:
        return None, None
    n = len(points)
    mt, md = sum(t for t, _ in points) / n, sum(d for _, d in points) / n
    var = sum((t - mt) ** 2 for t, _ in points)
    if not var:
        return None, None
    cs = sum((t - mt) * (d - md) for t, d in points) / var
    d_prime = md - cs * mt
    if not (2.5 <= cs <= 7.5 and 20 <= d_prime <= 800):
        return None, None
    return round(cs, 3), round(d_prime)


def _bands(hist):
    """(seconds, metres, average speed) per band."""
    for seconds, metres in hist.values():
        if seconds:
            yield seconds, metres, metres / seconds


def d_prime_used(hist, cs):
    """Metres 'above' critical speed: sum of (speed - CS) x seconds over everything faster than CS."""
    if not cs:
        return 0.0
    return sum(metres - cs * seconds for seconds, metres, v in _bands(hist) if v > cs)


def near_top_metres(hist, vmax):
    """Metres run at 90% of top speed or faster."""
    if not vmax:
        return 0.0
    return sum(metres for seconds, metres, v in _bands(hist) if v >= 0.9 * vmax)


# ---------------------------------------------------------------- hills
#
# Speed points come from pace, so an uphill rep scored as easier than it was (10 x 300 m up a steady 5% hill on
# Oct 17, 2024: 214 points as run). An uphill rep is scored at its flat-equivalent pace: actual speed x (1 + 0.03 x
# grade%), about the rise in effort (Curtis's own rule; Minetti's energy-cost curve, x1.30 at 5%, made those reps
# 3:39/mi, faster than his flat 200s). Capped at his best flat pace for a rep that long. Near-sprint running is leg
# stress, so uphill reps count at their real ground speed; fast downhill running loads the legs more, so its
# near-sprint metres count x(1 + 0.03 x |grade%|).

HILL_GRADE = 3.0          # % grade, either way, before a rep counts as a hill
HILL_PER_PERCENT = 0.03   # effort per % of grade
GRADE_ENDS = 3            # s: elevation at each end of a rep is the average over this many seconds either side
CAP_SHARE = (0.67, 1.5)   # "a rep that long": flat reps from 2/3 to 1.5 x its distance


def rep_grade(effort, times, alts):
    """A rep's average grade in % (climb / distance over the whole rep; the elevation at each end averaged over a few
    seconds, since a single reading wobbles), or None without elevation."""
    if not alts or not effort.get("metres"):
        return None
    start, end = effort["at"], effort["at"] + effort["seconds"]

    def near(at):
        found = [a for t, a in zip(times, alts) if a is not None and abs(t - at) <= GRADE_ENDS]
        return sum(found) / len(found) if found else None

    a, b = near(start), near(end)
    if a is None or b is None:
        return None
    return round((b - a) / effort["metres"] * 100, 1)


def _distance(a, b):
    """Local distance in metres for two nearby route samples."""
    return 111320 * math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def _late_climb(e, times, speeds, alts, ll, stop):
    """Return the delayed climb, GPS endpoints and whether the recovery confirms a return."""
    start, metres = e["at"], e["metres"]
    end = start + e["seconds"]
    left = bisect_left(times, start - GRADE_ENDS)
    right = bisect_left(times, min(stop, end + 151))
    samples = [(times[i], alts[i]) for i in range(left, min(right, len(alts))) if alts[i] is not None]
    # Reject one-sample spikes at either extreme. The bottom can lag into the next stride too.
    smooth = [(t, statistics.median((a, b, c))) for (_, a), (t, b), (_, c)
              in zip(samples, samples[1:], samples[2:])]
    bottom = [a for t, a in smooth if t <= end]
    late = [(a, t) for t, a in smooth if end + GRADE_ENDS < t <= end + 35]
    if not bottom or not late:
        return None
    peak, at = max(late, key=lambda pair: pair[0])
    floor = min(bottom)
    if peak - floor < 2 or peak - bottom[-1] < 1:
        return None
    jog = [v for v in speeds[bisect_right(times, end):bisect_right(times, at)] if v is not None]
    if len(jog) < 3 or statistics.median(jog) >= 0.8 * e["avg_mps"]:
        return None
    fell = any(t > at and a <= peak - 0.55 * (peak - floor) for t, a in smooth)
    route = [(times[i], ll[i // LL_STEP]) for i in range(left + (-left % LL_STEP), right, LL_STEP)
             if i // LL_STEP < len(ll) and ll[i // LL_STEP]]
    def nearest(when):
        points = [(abs(t - when), p) for t, p in route if abs(t - when) <= GRADE_ENDS]
        return min(points, default=(None, None), key=lambda pair: pair[0])[1]

    origin, finish = nearest(start), nearest(end)
    if origin and finish and _distance(origin, finish) > metres * 0.6:
        away = _distance(origin, finish)
        # The lap can end before the runner brakes and turns. Allow a short runout only
        # if the track comes back inside the lap line, even when the peak came early.
        for t, p in route:
            if end + 5 <= t <= end + 60:
                beyond = _distance(origin, p) - away
                # Allow another sample's worth of distance for the coarse GPS finish.
                if beyond > 35:
                    return floor, peak, origin, finish, False
                if beyond < -10:
                    return floor, peak, origin, finish, True
                if beyond > 15:
                    fell = False  # an altitude cycle alone could be an uphill recovery
    return floor, peak, origin, finish, fell


def _delayed_grades(efforts, times, speeds, alts, ll):
    """Use a complete climb for incomplete descents only on consecutive repeats of the same GPS segment."""
    previous = None
    grades = {}
    for i, e in enumerate(efforts):
        stop = efforts[i + 1]["at"] if i + 1 < len(efforts) else math.inf
        climb = (_late_climb(e, times, speeds, alts, ll, stop)
                 if 15 <= e["seconds"] <= 45 and e["metres"] and stop > e["at"] + e["seconds"] else None)
        if not climb:
            previous = None
            continue
        floor, peak, origin, finish, returned = climb
        match = None
        if previous and origin and finish:
            low, high, a, b = previous
            if (a and b and _distance(origin, a) < 20 and _distance(finish, b) < 20
                    and abs(peak - high) <= 2 and abs(floor - low) <= 3):
                match = low, high
        # The runner can leave at the top after the last repeat. Only reuse a
        # confirmed climb here, never the rise from an onward recovery jog.
        if not returned and not (match and i == len(efforts) - 1):
            previous = None
            continue
        if match:
            low, high = match
            if not returned or (floor > low and peak - floor < high - low):
                # Keep the endpoints paired so barometer drift cannot inflate the climb.
                floor, peak = low, high
        previous = floor, peak, origin, finish
        grade = round(100 * (peak - floor) / e["metres"], 1)
        if grade >= HILL_GRADE:
            grades[i] = grade
    return grades


def grade_key(group):
    """Match the recorded stretches, never a group number that could move after reanalysis."""
    return ",".join(str(e["at"]) for e in group["items"])


def add_grades(efforts, times, speeds, alts, *, correct_lag=False, ll=None, overrides=None):
    """Give each rep its grade; a hill rep (|grade| >= HILL_GRADE) also keeps its own speed histogram, so its
    hill credit can be scored at whatever threshold pace and top speed he has then."""
    # Keep the frozen research scores on their original endpoint rule.
    delayed = _delayed_grades(efforts, times, speeds, alts, ll or []) if correct_lag and alts else {}
    manual = {}
    if overrides:
        for g in groups(efforts):
            value = overrides.get(grade_key(g))
            if value is not None:
                manual.update({e["at"]: value for e in g["items"]})
    for i, e in enumerate(efforts):
        for key in ("grade", "detected_grade", "hist"):
            e.pop(key, None)
        grade = rep_grade(e, times, alts)
        if i in delayed and grade is not None and -HILL_GRADE < grade < delayed[i]:
            grade = delayed[i]
        if e["at"] in manual:
            e["detected_grade"] = grade
            grade = manual[e["at"]]
        if grade is None:
            continue
        e["grade"] = grade
        if abs(grade) >= HILL_GRADE:
            inside = [(t, v) for t, v in zip(times, speeds) if e["at"] <= t <= e["at"] + e["seconds"]]
            e["hist"] = histogram([t for t, _ in inside], [v for _, v in inside])


def uphill(e):
    return (e.get("grade") or 0) >= HILL_GRADE


def downhill(e):
    return (e.get("grade") or 0) <= -HILL_GRADE


def hill_factor(e):
    return 1 + HILL_PER_PERCENT * abs(e.get("grade") or 0)


def flat_reps(runs):
    """[(metres, m/s)] for his flat reps in these runs (no grade known counts as flat): the caps."""
    return [(e["metres"], e["avg_mps"]) for r in runs for e in r["efforts"]
            if e.get("metres") and e.get("avg_mps") and not uphill(e) and not downhill(e)]


def flat_cap(e, flats, vmax=None):
    """His best flat speed for a rep this long, or his top speed when he has no flat rep near that length."""
    near = [v for m, v in flats or [] if CAP_SHARE[0] * e["metres"] <= m <= CAP_SHARE[1] * e["metres"]]
    return max(near) if near else vmax


def flat_factor(e, flats, vmax=None):
    """What an uphill rep's speeds are multiplied by: 1 + 0.03 x grade, held to his best flat speed for its length
    (never below 1)."""
    factor = hill_factor(e)
    cap = flat_cap(e, flats, vmax)
    if cap and e.get("avg_mps"):
        factor = min(factor, cap / e["avg_mps"])
    return max(1.0, factor)


def hill_points(efforts, cs, flats=None, vmax=None):
    """Speed points uphill reps add over their as-run score: each speed band scored at flat-equivalent speed."""
    if not cs:
        return 0.0
    extra = 0.0
    for e in efforts:
        if not uphill(e) or not e.get("hist"):
            continue
        f = flat_factor(e, flats, vmax)
        for seconds, metres, v in _bands(e["hist"]):
            extra += max(0.0, v * f - cs) * seconds - max(0.0, v - cs) * seconds
    return extra


def downhill_near(efforts, vmax):
    """Near-sprint metres downhill reps add: their near-sprint metres x 0.03 x |grade%|."""
    return sum(near_top_metres(e["hist"], vmax) * (hill_factor(e) - 1)
               for e in efforts if downhill(e) and e.get("hist"))


def run_load(hist, efforts, model):
    """(speed points or None without a threshold pace, near-sprint metres) for one run, hills included."""
    cs, vmax, flats = model.get("cs"), model.get("vmax"), model.get("flats")
    points = d_prime_used(hist, cs) + hill_points(efforts, cs, flats, vmax) if cs else None
    return points, near_top_metres(hist, vmax) + downhill_near(efforts, vmax)


def hill_view(e, model):
    """For the run page: {grade, flat_pace (uphill), capped, near_factor (downhill)}, or None on the flat."""
    if uphill(e):
        f = flat_factor(e, model.get("flats"), model.get("vmax"))
        return {"grade": e["grade"], "flat_pace": pace(e["avg_mps"] * f),
                "capped": f < hill_factor(e) - 1e-9}
    if downhill(e):
        return {"grade": e["grade"], "near_factor": round(hill_factor(e), 2)}
    return None


# ---------------------------------------------------------------- reading runs from Strava


LL_STEP = 3   # route points kept: every 3rd sample


def _pack_series(obj):
    """JSON-compatible data -> versioned compressed SQLite TEXT."""
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    return "z1:" + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def _unpack_series(raw):
    """Read versioned storage, legacy JSON, or the former unprefixed zlib/base64 format."""
    if not raw:
        return {}
    if raw.startswith("z1:"):
        return json.loads(zlib.decompress(base64.b64decode(raw[3:])))
    if raw.lstrip().startswith(("{", "[")):
        return json.loads(raw)
    return json.loads(zlib.decompress(base64.b64decode(raw)))


def migrate_series_storage(db, batch_size=100):
    """Version existing run series once, then reclaim their freed SQLite pages once."""
    conn = db.connect()
    conn.execute("CREATE TABLE IF NOT EXISTS app_migrations "
                 "(key TEXT PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP)")
    packed_key = "trainer-run-series-z1"
    vacuum_key = "trainer-run-series-z1-vacuum"
    packed = conn.execute("SELECT 1 FROM app_migrations WHERE key=?", (packed_key,)).fetchone()
    changed = 0
    if not packed:
        while True:
            rows = conn.execute(
                "SELECT user_id, external_id, series FROM tr_run_speed "
                "WHERE series != '' AND series NOT LIKE 'z1:%' LIMIT ?", (batch_size,)).fetchall()
            if not rows:
                break
            for row in rows:
                conn.execute("UPDATE tr_run_speed SET series=? WHERE user_id=? AND external_id=?",
                             (_pack_series(_unpack_series(row["series"])), row["user_id"], row["external_id"]))
                changed += 1
            conn.commit()
        conn.execute("INSERT OR IGNORE INTO app_migrations (key) VALUES (?)", (packed_key,))
        conn.commit()

    vacuumed = conn.execute("SELECT 1 FROM app_migrations WHERE key=?", (vacuum_key,)).fetchone()
    needs_vacuum = bool(changed or packed)  # `packed` without `vacuumed` means a previous VACUUM was interrupted.
    if not vacuumed and needs_vacuum:
        conn.execute("VACUUM")
        conn.execute("INSERT OR IGNORE INTO app_migrations (key) VALUES (?)", (vacuum_key,))
        db._commit()
    elif not vacuumed:
        # A new/empty database has nothing to reclaim and should never VACUUM on later starts.
        conn.execute("INSERT OR IGNORE INTO app_migrations (key) VALUES (?)", (vacuum_key,))
        conn.commit()
    return changed


def pack(streams):
    """Strava streams -> compact text: times (s), speed (cm/s), distance (dm), elevation (dm), heart rate, route every
    LL_STEP."""
    get = lambda k: (streams.get(k) or {}).get("data") or []
    times, speeds, dists, hr, ll = get("time"), get("velocity_smooth"), get("distance"), get("heartrate"), get("latlng")
    alts = get("altitude")
    n = len(times)
    series = {"t": [int(t) for t in times],
              "v": [None if v is None else round(v * 100) for v in (speeds + [None] * n)[:n]],
              "d": [None if d is None else round(d * 10) for d in (dists + [None] * n)[:n]],
              "a": [None if a is None else round(a * 10) for a in (alts + [None] * n)[:n]] if alts else [],
              "hr": [None if h is None else int(h) for h in (hr + [None] * n)[:n]] if hr else [],
              "ll": [[round(p[0], 5), round(p[1], 5)] if p else None for p in ll[::LL_STEP]] if ll else []}
    if streams.get("laps"):   # laps he pressed on his watch (COROS runs): [{start, seconds, metres}]
        series["laps"] = streams["laps"]
    return _pack_series(series)


def unpack(text):
    """compact text -> {t, v (m/s), d (m), a (m), hr, ll} lists; {} when there's nothing. alt_read: it was read with
    elevation in mind (kept since version 14), whether or not the run had any."""
    if not text:
        return {}
    s = _unpack_series(text)
    return {"t": s["t"], "v": [None if v is None else v / 100 for v in s["v"]],
            "d": [None if d is None else d / 10 for d in s["d"]], "hr": s.get("hr") or [], "ll": s.get("ll") or [],
            "a": [None if a is None else a / 10 for a in s.get("a") or []], "alt_read": "a" in s,
            "laps": s.get("laps") or []}


def summarize(series, easy=None, overrides=None):
    """Everything kept about one run, from its series."""
    times, speeds, dists = series.get("t") or [], series.get("v") or [], series.get("d") or []
    efforts, usual = find_efforts(times, speeds, dists, easy, series.get("laps"))
    add_grades(efforts, times, speeds, series.get("a"), correct_lag=True, ll=series.get("ll"), overrides=overrides)
    altitude = [(d, a) for d, a in zip(dists, series.get("a") or []) if d is not None and a is not None]
    net_elevation = altitude[-1][1] - altitude[0][1] if len(altitude) >= 2 else None
    net_distance = altitude[-1][0] - altitude[0][0] if len(altitude) >= 2 else 0
    net_grade = 100 * net_elevation / net_distance if net_distance > 0 else None
    return {"strides": sum(1 for e in efforts if e["kind"] == "stride"), "efforts_json": json.dumps(efforts),
            "stride_mps": stride_speed(efforts), "usual_mps": usual, "best5_mps": top_speed(times, speeds),
            "hist_json": json.dumps(histogram(times, speeds)), "bests_json": json.dumps(best_efforts(times, dists, speeds)),
            "durs_json": json.dumps(best_by_time(times, dists)), "net_elevation_m": net_elevation,
            "net_grade_pct": net_grade}


def fit_excluded(run):
    """Whether a run's efforts stay out of critical-speed fitting (mileage and history are unchanged)."""
    policy = run.get("pace_fit_policy") or "auto"
    if policy == "include":
        return False
    if policy == "exclude":
        return True
    return (run.get("net_elevation_m") is not None and run["net_elevation_m"] <= -25 and
            run.get("net_grade_pct") is not None and run["net_grade_pct"] <= -1.0)


def set_group_grade(db, user_id, external_id, group, grade):
    """Rescore just the measured efforts. None restores detection, zero explicitly means flat."""
    if grade is not None and not -100 <= grade <= 100:
        raise ValueError("Enter a grade between -100 and 100 percent.")
    conn = ensure(db)
    key = (user_id, str(external_id))
    row = conn.execute("SELECT series, efforts_json, grade_overrides_json FROM tr_run_speed "
                       "WHERE user_id=? AND external_id=?", key).fetchone()
    if not row or not row["series"]:
        return False
    efforts = json.loads(row["efforts_json"])
    if not any(grade_key(g) == group for g in groups(efforts)):
        return False
    overrides = json.loads(row["grade_overrides_json"] or "{}")
    if grade is None:
        overrides.pop(group, None)
    else:
        overrides[group] = round(grade, 1)
    series = unpack(row["series"])
    add_grades(efforts, series["t"], series["v"], series["a"], correct_lag=True,
               ll=series["ll"], overrides=overrides)
    changed = conn.execute("UPDATE tr_run_speed SET grade_overrides_json=?, efforts_json=? "
                           "WHERE user_id=? AND external_id=? AND efforts_json=?",
                           (json.dumps(overrides), json.dumps(efforts), *key, row["efforts_json"])).rowcount
    db._commit()
    return bool(changed)


def set_fit_policy(db, user_id, external_id, policy):
    if policy not in {"auto", "exclude", "include"}:
        raise ValueError("Unknown pace fitting policy")
    ensure(db)
    changed = db.connect().execute("UPDATE tr_run_speed SET pace_fit_policy=? WHERE user_id=? AND external_id=?",
                                   (policy, user_id, str(external_id))).rowcount
    db._commit()
    return bool(changed)


def easy_speed(db, user_id, today=None):
    """His easy speed: the middle of the slower half of his runs' usual speeds in the last FIT_WEEKS (None if fewer
    than 5 runs are read)."""
    ensure(db)
    since = ((today or local_today()) - timedelta(weeks=FIT_WEEKS)).isoformat()
    from . import source_policy

    until = (today or local_today()).isoformat()
    sql = ("SELECT DISTINCT s.usual_mps, w.source FROM tr_run_speed s "
           "JOIN trainer_imported_workouts w ON w.user_id=s.user_id AND w.external_id=s.external_id "
           "WHERE s.user_id = ? AND s.day BETWEEN ? AND ? AND s.usual_mps > 0")
    try:
        rows = db.connect().execute(sql + " AND COALESCE(w.strava_deleted_at, '') = ''",
                                    (user_id, since, until)).fetchall()
    except Exception as exc:
        if "no such column: w.strava_deleted_at" not in str(exc):
            raise
        rows = db.connect().execute(sql, (user_id, since, until)).fetchall()
    usual = sorted(r["usual_mps"] for r in rows if source_policy.allows(r["source"], "owner_calculation"))
    return statistics.median(usual[:max(1, len(usual) // 2)]) if len(usual) >= 5 else None


def strava_laps(db, user_id, external_id, times):
    """His watch laps on a Strava run (saved with its details, laps_json) as [{start, seconds, metres}] on the
    stream's clock, so reps get the watch's own times like COROS runs. [] when there's one lap or none."""
    try:
        row = db.connect().execute("SELECT laps_json FROM trainer_imported_workouts WHERE user_id = ? AND "
                                   "external_id = ?", (user_id, str(external_id))).fetchone()
        laps = json.loads(row["laps_json"] or "[]") if row else []
    except Exception:
        return []
    out = []
    for lap in laps if len(laps) > 1 else []:
        i = lap.get("start_index")
        if not isinstance(i, int) or not 0 <= i < len(times) or not lap.get("elapsed_time"):
            return []   # not lined up with this stream: leave it to the speed data
        out.append({"start": times[i], "seconds": float(lap["elapsed_time"]),
                    "metres": round(float(lap.get("distance") or 0), 1)})
    return out


def _store(db, user_id, external_id, day, packed, easy):
    series = unpack(packed)
    if series and not series.get("laps"):   # a Strava run: his laps come with its details
        series["laps"] = strava_laps(db, user_id, external_id, series.get("t") or [])
    conn = ensure(db)
    existing = conn.execute("SELECT pace_fit_policy, grade_overrides_json FROM tr_run_speed "
                            "WHERE user_id=? AND external_id=?",
                            (user_id, str(external_id))).fetchone()
    saved = (existing["grade_overrides_json"] if existing else None) or "{}"
    row = {"user_id": user_id, "external_id": str(external_id), "day": str(day)[:10], "version": VERSION,
           "series": packed, "alt_read": int(bool(series.get("alt_read"))), "grade_overrides_json": saved,
           **summarize(series, easy, json.loads(saved))}
    if existing:
        row["pace_fit_policy"] = existing["pace_fit_policy"] or "auto"
    conn.execute(f"INSERT OR REPLACE INTO tr_run_speed ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 list(row.values()))
    return conn, row


AT_ONCE = 5   # runs asked of Strava at the same time (each takes about a second)


def _fetch(sync, token, external_id):
    from .strava import API

    return sync.call(f"{API}/activities/{external_id}/streams?keys=time,velocity_smooth,distance,heartrate,latlng,"
                     "altitude&key_by_type=true", token=token)


def analyze(sync, user_id, external_id, day):
    """Fetch one run's streams, keep them and their summary, tick planned strides. Returns the row."""
    return _keep(sync.db, user_id, external_id, day, _fetch(sync, sync._token(user_id), external_id),
                 easy_speed(sync.db, user_id))


def _keep(db, user_id, external_id, day, data, easy):
    conn, row = _store(db, user_id, external_id, day, pack(data if isinstance(data, dict) else {}), easy)
    efforts = json.loads(row["efforts_json"])
    strides = [e for e in efforts if e["kind"] == "stride"]
    if strides:
        # Planned strides that day are done (only ticks; never unticks what he checked himself).
        try:
            conn.execute("UPDATE tr_sessions SET strides_done = 1 WHERE user_id = ? AND day = ? AND strides > 0",
                         (user_id, row["day"]))
        except Exception:  # no plan yet: nothing to tick
            pass
    db._commit()
    return dict(row, efforts=efforts)


def _waiting(db, user_id, limit, today=None):
    since = ((today or local_today()) - timedelta(weeks=LOOKBACK_WEEKS)).isoformat()
    ensure(db)
    return db.connect().execute(
        """SELECT w.external_id, substr(COALESCE(NULLIF(w.started_at_local, ''), w.started_at), 1, 10) AS day
           FROM trainer_imported_workouts w
           LEFT JOIN tr_run_speed s ON s.user_id = w.user_id AND s.external_id = w.external_id
           WHERE w.user_id = ? AND w.source = 'strava' AND w.workout_category LIKE 'run%'
             AND COALESCE(w.strava_deleted_at, '') = '' AND w.started_at >= ?
             AND (s.external_id IS NULL OR (s.version < ? AND COALESCE(s.series, '') = '')
                  OR (s.version >= ? AND COALESCE(s.alt_read, 0) = 0 AND COALESCE(s.series, '') != ''
                      AND COALESCE(s.efforts_json, '[]') NOT IN ('[]', '')))
           ORDER BY w.started_at DESC LIMIT ?""", (user_id, since, VERSION, VERSION, limit)).fetchall()
    # The last line: runs with fast stretches kept before elevation was read, read once more for their reps' grades.


def stale_count(db, user_id):
    """Runs kept from Strava whose summary is from an older version (worked out again here, no Strava needed)."""
    ensure(db)
    return db.connect().execute("SELECT COUNT(*) FROM tr_run_speed WHERE user_id = ? AND version < ? AND series != ''",
                                (user_id, VERSION)).fetchone()[0]


def waiting_count(db, user_id):
    """Runs still to read from Strava or to work out again."""
    return len(_waiting(db, user_id, 10000)) + stale_count(db, user_id)


def refresh(db, user_id, limit=40):
    """Work out again (newest first, up to `limit`) runs whose streams are kept but whose summary is older (no
    Strava needed). Bounded so one sync step stays short; the Overview keeps stepping until none are left."""
    ensure(db)
    rows = db.connect().execute("SELECT external_id, day, series FROM tr_run_speed WHERE user_id = ? AND version < ? "
                                "AND series != '' ORDER BY day DESC LIMIT ?", (user_id, VERSION, limit)).fetchall()
    easy = easy_speed(db, user_id)
    for r in rows:
        _store(db, user_id, r["external_id"], r["day"], r["series"], easy)
    # Runs Strava had nothing for (no GPS; saved empty since version 6) stay done: asking again wouldn't help.
    empty = db.connect().execute("UPDATE tr_run_speed SET version = ? WHERE user_id = ? AND version >= 6 "
                                 "AND version < ? AND series = ''", (VERSION, user_id, VERSION)).rowcount
    if rows or empty:
        db._commit()
    return len(rows)


class Filled(int):
    """How many runs were read; .limited is True when Strava said "too many requests" (try again in a while)."""
    limited = False


def fill(sync, user_id, limit=5):
    """Read up to `limit` runs not read yet, newest first, AT_ONCE at a time. Stops quietly on Strava trouble (the
    rest are tried next time)."""
    from concurrent.futures import ThreadPoolExecutor

    from .strava import StravaError

    sync._conn()  # the log's extra columns
    reworked = refresh(sync.db, user_id)
    rows = _waiting(sync.db, user_id, limit)
    if not rows:
        return Filled(reworked)
    token = sync._token(user_id)  # once, before the parallel requests

    def get(row):
        try:
            return row, _fetch(sync, token, row["external_id"]), None
        except StravaError as exc:
            return row, None, exc

    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        results = list(pool.map(get, rows))
    easy = easy_speed(sync.db, user_id)
    done, limited = 0, False
    for row, data, exc in results:  # saved one at a time, here (the database isn't shared across threads)
        if exc is None:
            _keep(sync.db, user_id, row["external_id"], row["day"], data, easy)
            done += 1
        elif "429" in str(exc):
            limited = True
        elif "404" in str(exc):
            # No streams to read (no GPS, or gone from Strava): mark it read with nothing in it, so it isn't asked
            # for again on every visit and the weeks around it can get their line.
            _save_empty(sync.db, user_id, row["external_id"], row["day"])
            done += 1
        else:
            print(f"Warning: couldn't read speed for run {row['external_id']}: {exc}")
    out = Filled(done + reworked)
    out.limited = limited
    return out


def read_now(sync, user_id, external_id):
    """Read one Strava run straight away when its streams (with elevation) aren't kept: fill() only goes back
    LOOKBACK_WEEKS, so an older run's page asks for it here. True when it was read. A run Strava had nothing for
    (saved empty) isn't asked again."""
    ensure(db := sync.db)
    row = db.connect().execute("SELECT version, series, alt_read FROM tr_run_speed WHERE user_id = ? AND "
                               "external_id = ?", (user_id, str(external_id))).fetchone()
    if row and ((row["series"] and row["alt_read"]) or (not row["series"] and row["version"] >= 6)):
        return False
    w = db.connect().execute(
        "SELECT substr(COALESCE(NULLIF(started_at_local, ''), started_at), 1, 10) AS day FROM trainer_imported_workouts "
        "WHERE user_id = ? AND source = 'strava' AND external_id = ? AND workout_category LIKE 'run%' AND "
        "COALESCE(strava_deleted_at, '') = ''", (user_id, str(external_id))).fetchone()
    if not w:
        return False
    from .strava import StravaError

    try:
        analyze(sync, user_id, external_id, w["day"])
    except StravaError as exc:
        if "404" not in str(exc):
            raise
        _save_empty(db, user_id, external_id, w["day"])
    return True


def _save_empty(db, user_id, external_id, day):
    conn = ensure(db)
    conn.execute("INSERT OR REPLACE INTO tr_run_speed (user_id, external_id, day, version) VALUES (?, ?, ?, ?)",
                 (user_id, str(external_id), str(day)[:10], VERSION))
    db._commit()


# ---------------------------------------------------------------- week by week


def _rows(db, user_id, since, until=None):
    ensure(db)
    until = until or date.max
    conn = db.connect()
    speed_columns = {r[1] for r in conn.execute("PRAGMA table_info(tr_run_speed)").fetchall()}
    durs_col = "s.durs_json" if "durs_json" in speed_columns else "'' AS durs_json"
    # Never select s.series here: it holds multi-MB compressed GPS streams unused by weekly/model fitting.
    cols = (f"s.external_id, s.day, s.efforts_json, s.hist_json, s.bests_json, {durs_col}, "
            "s.best5_mps, s.usual_mps, s.net_elevation_m, s.net_grade_pct, s.pace_fit_policy")
    workout_columns = {r[1] for r in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
    if {"user_id", "external_id", "strava_deleted_at"} <= workout_columns:
        # A watch activity can briefly arrive through Strava before its COROS copy. COROS keeps the old import row
        # marked as replaced, and its already-computed speed row remains for provenance. It must not become a second
        # performance here: otherwise one race's long effort and its replaced copy's short effort look independent.
        rows = conn.execute(
            f"""SELECT {cols} FROM tr_run_speed s
               WHERE s.user_id = ? AND s.day BETWEEN ? AND ?
                 AND NOT EXISTS (
                   SELECT 1 FROM trainer_imported_workouts w
                   WHERE w.user_id = s.user_id AND w.external_id = s.external_id
                     AND COALESCE(w.strava_deleted_at, '') != ''
                 )
                 {'''AND NOT EXISTS (
                   SELECT 1 FROM trainer_imported_workouts c
                   WHERE c.user_id = s.user_id AND c.source = 'coros'
                     AND COALESCE(c.strava_external_id, '') = s.external_id
                 )''' if 'strava_external_id' in workout_columns else ''}
               ORDER BY s.day""", (user_id, since.isoformat(), until.isoformat())).fetchall()
    else:
        rows = conn.execute(f"SELECT {cols} FROM tr_run_speed s WHERE s.user_id = ? AND s.day BETWEEN ? AND ? ORDER BY s.day",
                            (user_id, since.isoformat(), until.isoformat())).fetchall()
    out = []
    for r in rows:
        out.append({"id": r["external_id"], "day": date.fromisoformat(r["day"]),
                    "efforts": json.loads(r["efforts_json"] or "[]"),
                    "hist": json.loads(r["hist_json"] or "{}"), "bests": json.loads(r["bests_json"] or "{}"),
                    "durs": json.loads(r["durs_json"] or "{}"),
                    "best5": r["best5_mps"], "usual": r["usual_mps"],
                    "net_elevation_m": r["net_elevation_m"], "net_grade_pct": r["net_grade_pct"],
                    "pace_fit_policy": r["pace_fit_policy"] or "auto"})
    return out


TYPICAL_D_PRIME = 150          # m: a trained distance runner's D' (used when there's no hard short effort)
LONG, SHORT = (600, 2400), (120, 420)
DISTANCE_NAMES = {"400": "400 m", "800": "800 m", "1000": "1K", "1609": "mile", "3000": "3K", "5000": "5K",
                  "10000": "10K"}


def distance_name(metres):
    """5000 -> "5K", 7242 -> "4.5 miles", 1609 -> "mile", 800 -> "800 m"."""
    named = next((DISTANCE_NAMES[k] for k in DISTANCE_NAMES if abs(float(k) - metres) <= 0.01 * float(k)), None)
    if named:
        return named
    miles = metres / METERS_PER_MILE
    if miles >= 0.95:
        text = f"{miles:.1f}".rstrip("0").rstrip(".")
        return f"{text} miles"
    return f"{int(round(metres, -1))} m"


def _effort_name(e):
    metres, seconds = e.get("shown", (e["m"], e["t"]))
    what = distance_name(metres)
    if e["src"] == "race":
        return f"your {what} race time"
    when = f"{e['day']:%b} {e['day'].day}"
    if what in DISTANCE_NAMES.values():
        return f"your {what} on {when}"
    return f"your {what} at {pace(metres / seconds)}/mi on {when}"


HARD = 1.45   # an effort counts toward critical speed only at 1.45 x his usual easy speed or faster (eased for long
              # efforts: see hard_speed)
RIEGEL = 1.06  # race-time formula exponent: T2 = T1 x (D2/D1)^1.06


def hard_speed(easy, seconds):
    """The speed an effort of this length must reach to count as hard: HARD x easy, eased past 20 minutes."""
    return HARD * easy * min(1.0, (1200 / seconds) ** 0.06)


def _as_long(e):
    """An effort over 40 minutes as its 40-minute equivalent (Riegel), remembering what it really was."""
    if e["t"] <= LONG[1]:
        return e
    return dict(e, m=e["m"] * (LONG[1] / e["t"]) ** (1 / RIEGEL), t=LONG[1], shown=(e["m"], e["t"]))


def estimate(efforts, typical=None):
    """(CS, D', how) from [{m, t, day, src}] (src "race": entered on Usual week; "run": from a run).

    Long effort L (10-40 min): the one giving the highest CS with a typical D'. Short effort S (2-7 min): the one
    furthest above that line (the most evidence of a bigger reserve). L and S together give both CS and D' when the
    answer is believable (D' 80-400 m); otherwise CS from L with the typical D'. Without a long effort, the full fit
    over whatever there is, if believable."""
    typical = typical or TYPICAL_D_PRIME   # his own speed advantage from Usual week, if he set one
    efforts = [_as_long(e) for e in efforts]
    longs = [e for e in efforts if LONG[0] <= e["t"] <= LONG[1]]
    shorts = [e for e in efforts if SHORT[0] <= e["t"] <= SHORT[1]]
    if longs:
        long = max(longs, key=lambda e: (e["m"] - typical) / e["t"])
        cs = (long["m"] - typical) / long["t"]
        # A best short stretch nested inside the long effort is not independent
        # evidence for the two-point fit. Pairing a race with its own quickest
        # few minutes can make a worse race raise CS, because both points move
        # together. Use a short effort from another activity, or keep the
        # conservative long-effort estimate when there is none.
        independent_shorts = [e for e in shorts if not e.get("activity_id") or
                              e.get("activity_id") != long.get("activity_id")]
        if independent_shorts:
            short = max(independent_shorts, key=lambda e: e["m"] - cs * e["t"])
            cs2 = (long["m"] - short["m"]) / (long["t"] - short["t"])
            dp2 = short["m"] - cs2 * short["t"]
            if 80 <= dp2 <= 400 and 2.5 <= cs2 <= 7.5:
                return round(cs2, 3), round(dp2), f"from {_effort_name(long)} and {_effort_name(short)}"
        if 2.5 <= cs <= 7.5:
            return round(cs, 3), typical, f"from {_effort_name(long)}"
    cs, dp = fit_critical_speed({str(e["m"]): e["t"] for e in efforts})
    return (cs, dp, "from your best efforts") if cs else (None, None, "")


def model_at(runs, end, races=None):
    """CS, D' and top speed from the FIT_WEEKS of runs up to `end`, and his race times if he entered any."""
    start = end - timedelta(weeks=FIT_WEEKS)
    window = [r for r in runs if start < r["day"] <= end]
    fit_window = [r for r in window if not fit_excluded(r)]
    races = dict(races or {})
    own = races.pop("advantage", None)   # his speed advantage from Usual week (plan.ADVANTAGE_KEY)
    efforts = [{"m": float(d), "t": t, "day": end, "src": "race", "activity_id": f"race:{d}"}
               for d, t in races.items() if t]
    usual = sorted(r["usual"] for r in fit_window if r.get("usual"))
    # His easy speed: the middle of the slower half of his runs (a race's own "usual" is race pace).
    easy = statistics.median(usual[:max(1, len(usual) // 2)]) if usual else None
    for r in fit_window:
        found = [(float(d), t) for d, t in r["bests"].items() if t]
        found += [(m, float(s)) for s, m in (r.get("durs") or {}).items() if m]
        for m, t in found:
            if easy and m / t < hard_speed(easy, t):
                continue  # not a hard effort: an easy or steady stretch
            efforts.append({"m": m, "t": t, "day": r["day"], "src": "run", "activity_id": r["id"]})
    cs, d_prime, how = estimate(efforts, typical=own)
    vmax = max((r["best5"] or 0 for r in window), default=0) or None
    # D' is only measured with a short hard effort (2-7 min) beside the long one. Otherwise it's his own number from
    # Usual week if he set one, or the typical value.
    measured = " and " in how or how == "from your best efforts"
    source = "measured" if measured else ("yours" if own else "typical")
    return {"cs": cs, "d_prime": d_prime, "vmax": vmax, "how": how, "d_prime_typical": bool(cs) and source == "typical",
            "d_prime_source": source if cs else "", "flats": flat_reps(fit_window)}


def load_status(load, fitness, over):
    """This week's speed load against speed fitness, in a word: easing off, holding, building, over the limit."""
    if over:
        return "over the limit"
    if not fitness:
        return "starting" if load else ""
    ratio = (load or 0) / fitness
    return "easing off" if ratio < EASING else "holding" if ratio <= HOLDING else "building"


def _supplemented(db, user_id):
    """Only live workouts in this database (possibly a source-filtered snapshot)."""
    from . import run_supplements
    conn = run_supplements._conn(db)
    if not conn.execute("SELECT 1 FROM tr_run_supplements WHERE user_id=? LIMIT 1", (user_id,)).fetchone():
        return {}
    linked = "OR a.external_id=w.strava_external_id" if any(
        c[1] == "strava_external_id" for c in conn.execute("PRAGMA table_info(trainer_imported_workouts)")) else ""
    rows = conn.execute(f"""SELECT w.external_id, w.id AS workout_id, w.title, w.distance_meters,
               COALESCE(s.day,substr(COALESCE(NULLIF(w.started_at_local,''),w.started_at),1,10)) AS day,
               s.hist_json, s.efforts_json FROM trainer_imported_workouts w
               LEFT JOIN tr_run_speed s ON w.user_id=s.user_id AND w.external_id=s.external_id
               WHERE w.user_id=? AND COALESCE(w.strava_deleted_at,'')='' AND w.source IN ('strava','coros')
               AND EXISTS (SELECT 1 FROM tr_run_supplements a WHERE a.user_id=w.user_id
                           AND (a.external_id=w.external_id {linked}))""", (user_id,)).fetchall()
    return {r["external_id"]: r for r in run_supplements.combined(db, user_id, rows) if r.get("added")}


def weekly(db, user_id, week_starts, races=None):
    """Per week (Monday -> numbers): critical speed and D' as of that week, speed work (D' used, tanks), top-speed
    metres, strides and stride speed, and the fast stretches by kind."""
    if not week_starts:
        return {}
    runs = _rows(db, user_id, week_starts[0] - timedelta(weeks=FIT_WEEKS + CHRONIC_WEEKS))
    from . import run_supplements
    # Keep model inputs unchanged, even for runs with no measured speed yet.
    scored = {r["id"]: r for r in runs}
    for key, row in _supplemented(db, user_id).items():
        hist, efforts = run_supplements.scoring(json.loads(row["hist_json"] or "{}"),
                                               json.loads(row["efforts_json"] or "[]"), row["added"])
        scored[key] = dict(id=key, day=date.fromisoformat(row["day"]), hist=hist, efforts=efforts)
    lead = [week_starts[0] - timedelta(weeks=n) for n in range(CHRONIC_WEEKS, 0, -1)]
    out = {}
    for w in lead + list(week_starts):
        end = w + timedelta(days=6)
        model = model_at(runs, end, races)
        week_runs = [r for r in scored.values() if w <= r["day"] <= end]
        loads = [(run_load(r["hist"], r["efforts"], model), r) for r in week_runs]
        per_run = [(points or 0.0, r) for (points, _), r in loads]
        used = sum(u for u, _ in per_run)
        top_run = max(per_run, key=lambda x: x[0], default=(0, None))[1]
        run_points = [{"id": r["id"], "day": r["day"], "points": round(u) if model["cs"] else None,
                       "summary": summary(r["efforts"])} for u, r in per_run]
        near = sum(n for (_, n), _ in loads)
        efforts = [e for r in week_runs for e in r["efforts"]]
        strides = [e["top_mps"] for e in efforts if e["kind"] == "stride"]
        kinds = {}
        for e in efforts:
            k = kinds.setdefault(e["kind"], {"count": 0, "metres": 0})
            k["count"] += 1
            k["metres"] += e["metres"]
        stride_mps = round(statistics.median(strides), 2) if strides else None
        out[w] = {"cs": model["cs"], "cs_pace": pace(model["cs"]), "d_prime": model["d_prime"],
                  "d_prime_typical": model.get("d_prime_typical", False),
                  "d_prime_source": model.get("d_prime_source", ""),
                  "near_top_pace": pace(0.9 * model["vmax"]) if model["vmax"] else None,
                  "cs_how": model["how"],
                  "vmax": model["vmax"], "speed_work": round(used) if model["cs"] else None,
                  "tanks": round(used / model["d_prime"], 1) if model["cs"] and model["d_prime"] else None,
                  "near_top": round(near), "strides": len(strides), "stride_mps": stride_mps,
                  "stride_pace": pace(stride_mps), "kinds": kinds, "read": len(week_runs), "runs": run_points,
                  "cause": ({"day": top_run["day"], "id": top_run["id"], "summary": summary(top_run["efforts"])}
                            if top_run and top_run["efforts"] else None)}
    unread = {date.fromisoformat(r["day"]) for r in _waiting(db, user_id, 10000)}
    for w in week_starts:
        before = [out[w - timedelta(weeks=n)] for n in range(1, CHRONIC_WEEKS + 1)]
        week = out[w]
        # The line needs the 4 weeks before (and this one) read; until then it would be wrongly low.
        week["line_ready"] = not any(w - timedelta(weeks=CHRONIC_WEEKS) <= d <= w + timedelta(days=6) for d in unread)
        work_usual = sum(b["speed_work"] or 0 for b in before) / CHRONIC_WEEKS
        top_usual = sum(b["near_top"] for b in before) / CHRONIC_WEEKS
        week["speed_fitness"] = round(work_usual) if week["line_ready"] else None
        week["work_line"] = (round(max(RATIO * work_usual, FLOOR_ADVANTAGE * week["d_prime"])) if week["d_prime"] else None)
        week["top_line"] = round(max(RATIO * top_usual, FLOOR_NEAR_TOP))
        if not week["line_ready"]:
            week["work_line"] = week["top_line"] = None
        week["work_over"] = bool(week["work_line"] and (week["speed_work"] or 0) > week["work_line"])
        week["top_over"] = bool(week["top_line"] and week["near_top"] > week["top_line"])
        ratios = [r for r in ((week["speed_work"] or 0) / week["work_line"] if week["work_line"] else 0,
                              week["near_top"] / week["top_line"] if week["top_line"] else 0)]
        week["times_line"] = round(max(ratios), 1)
        week["how_over"] = ("well over" if week["times_line"] >= WELL_OVER else "a little over") \
            if (week["work_over"] or week["top_over"]) else ""
        week["load_status"] = load_status(week["speed_work"], work_usual, week["work_over"])
    return {w: out[w] for w in week_starts}


def latest(db, user_id):
    """The most recent run with fast stretches: {day, id, summary}, or None."""
    runs = recent(db, user_id, limit=1, fast_only=True)
    return runs[0] if runs else None


def titles(db, user_id, ids):
    """{strava id: (title, miles)} for runs in his log."""
    if not ids:
        return {}
    rows = db.connect().execute(
        f"SELECT external_id, title, distance_meters FROM trainer_imported_workouts WHERE user_id = ? AND "
        f"source IN ('strava', 'coros') AND external_id IN ({', '.join('?' * len(ids))})", [user_id, *ids]).fetchall()
    from . import run_supplements
    rows = run_supplements.combined(db, user_id, rows)
    return {r["external_id"]: (r["title"] or "Run", round((r["distance_meters"] or 0) / METERS_PER_MILE, 1))
            for r in rows}


def recent(db, user_id, limit=10, fast_only=False, races=None, model=None):
    """His latest runs with what was fast in them and their speed points (at today's threshold pace):
    [{id, day, title, miles, summary, points}]."""
    ensure(db)
    if model is None:
        model = model_at(_rows(db, user_id, local_today() - timedelta(weeks=FIT_WEEKS)), local_today(), races)
    cs = model["cs"]
    workout_columns = {r[1] for r in db.connect().execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
    orphan_filter = ("AND NOT EXISTS (SELECT 1 FROM trainer_imported_workouts c WHERE c.user_id=s.user_id "
                     "AND c.source='coros' AND COALESCE(c.strava_external_id, '')=s.external_id)"
                     if "strava_external_id" in workout_columns else "")
    rows = db.connect().execute(
        f"""SELECT s.external_id, s.day, s.efforts_json, s.hist_json, w.id AS workout_id,
                   w.title, w.distance_meters
            FROM tr_run_speed s LEFT JOIN trainer_imported_workouts w
              ON w.user_id = s.user_id AND w.external_id = s.external_id AND w.source IN ('strava', 'coros')
            WHERE s.user_id = ? {"AND s.efforts_json NOT IN ('[]', '')" if fast_only else ""}
              {orphan_filter}
            ORDER BY s.day DESC LIMIT ?""", (user_id, limit)).fetchall()
    from . import run_supplements
    candidates = {r["external_id"]: dict(r) for r in rows}
    candidates.update(_supplemented(db, user_id))
    result = []
    for r in sorted(candidates.values(), key=lambda row: row["day"], reverse=True):
        hist, efforts = run_supplements.scoring(json.loads(r["hist_json"] or "{}"),
                                               json.loads(r["efforts_json"] or "[]"), r.get("added", {}))
        if fast_only and not efforts:
            continue
        result.append({"id": r["external_id"], "workout_id": r["workout_id"], "day": r["day"],
                       "title": r["title"] or "Run",
                       "miles": round((r["distance_meters"] or 0) / METERS_PER_MILE, 1),
                       "summary": summary(efforts),
                       "efforts": [{"kind": e.get("kind")} for e in efforts],
                       "points": round(run_load(hist, efforts, model)[0]) if cs else None})
        if len(result) >= limit:
            break
    return result


def week_runs(db, user_id, monday, races=None):
    """One week for its own page: the week's numbers and each run with its speed points."""
    week = weekly(db, user_id, [monday], races)[monday]
    names = titles(db, user_id, [r["id"] for r in week["runs"]])
    week["runs"] = sorted([dict(r, title=names.get(r["id"], ("Run", 0))[0], miles=names.get(r["id"], ("Run", 0))[1])
                           for r in week["runs"]], key=lambda r: r["day"])
    return week


def explain(db, user_id, races=None, today=None, weeks=16):
    """The numbers for "How these numbers work": his threshold pace and where it came from, two worked 400 m examples
    at his threshold pace, and his recent weeks over the safe limit."""
    today = today or local_today()
    monday = today - timedelta(days=today.weekday())
    model = model_at(_rows(db, user_id, today - timedelta(weeks=FIT_WEEKS)), today, races)
    cs = model["cs"]
    examples = None
    if cs:
        # A 400 a little faster than threshold pace (8%), and a fast one (54% faster): for him, 81 s and 57 s.
        def rep(factor):
            seconds = round(400 / (cs * factor))
            return {"seconds": seconds, "pacer": round(cs * seconds), "points": round(400 - cs * seconds)}
        steady, fast = rep(1.08), rep(1.54)
        examples = {"steady": steady, "fast": fast,
                    "fast_reps": round(18 * steady["points"] / fast["points"]) if fast["points"] > 0 else None}
    starts = [monday - timedelta(weeks=n) for n in range(weeks - 1, -1, -1)]
    over = [{"week": w.isoformat(), "label": f"{w:%b} {w.day}", "times": v["times_line"], "how": v["how_over"]}
            for w, v in weekly(db, user_id, starts, races).items() if v["how_over"]]
    return {"cs_pace": pace(cs), "cs_how": model["how"], "examples": examples, "over": over[-3:][::-1],
            "advantage_m": round(model["d_prime"]) if model["d_prime"] else None,
            "advantage_typical": model.get("d_prime_typical", False), "typical_m": TYPICAL_D_PRIME,
            "cs": cs, "d_prime": model["d_prime"], "vmax": model["vmax"],
            "vmax_pace": pace(model["vmax"]) if model["vmax"] else None,
            "near_top_pace": pace(0.9 * model["vmax"]) if model["vmax"] else None,
            "ratio": RATIO, "chronic_weeks": CHRONIC_WEEKS, "well_over": WELL_OVER, "easing": EASING,
            "holding": HOLDING, "floor": FLOOR_ADVANTAGE}


def hard_efforts(db, user_id, weeks=52, today=None, limit=12, races=None):
    """His hardest long efforts (10 minutes or more, any length) in the last `weeks`: per run its best one, the
    `limit` strongest by the threshold pace each implies, oldest first. For "how am I progressing" questions."""
    today = today or local_today()
    runs = _rows(db, user_id, today - timedelta(weeks=weeks))
    easy = easy_speed(db, user_id, today)
    found = []
    for r in runs:
        candidates = [(float(d), t) for d, t in r["bests"].items() if t]
        candidates += [(m, float(s)) for s, m in (r.get("durs") or {}).items() if m]
        best = None
        for m, t in candidates:
            if t < LONG[0] or (easy and m / t < hard_speed(easy, t)):
                continue
            e = _as_long({"m": m, "t": t, "day": r["day"], "src": "run"})
            cs = (e["m"] - TYPICAL_D_PRIME) / e["t"]
            if best is None or cs > best[0]:
                best = (cs, m, t)
        if best:
            found.append((best, r))
    found = sorted(found, key=lambda x: -x[0][0])[:limit]
    names = titles(db, user_id, [r["id"] for _, r in found])
    return sorted([{"run_id": r["id"], "day": r["day"].isoformat(), "title": names.get(r["id"], ("Run", 0))[0],
                    "effort": f"{distance_name(m)} in {clock(t)} ({pace(m / t)}/mi)",
                    "threshold_pace_it_suggests": pace(cs)} for (cs, m, t), r in found], key=lambda e: e["day"])
