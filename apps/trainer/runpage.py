"""One run, in detail (/apps/trainer/run/<strava id>): what was fast in it, a route map and a speed chart drawn from
its kept streams (speed.py), the speed work it did, and its best steady efforts. Drawings are plain SVG made here;
no map service is called (the route is drawn on its own, without a street map underneath)."""

import json
import math
import statistics
from bisect import bisect_left, bisect_right
from datetime import date, timedelta

from . import clock, speed

W, H = 600, 170          # speed chart
MAP_W = 600              # route map width (height follows the route's shape)


def _workout(db, user_id, external_id):
    row = db.connect().execute(
        "SELECT * FROM trainer_imported_workouts WHERE user_id = ? AND source IN ('strava', 'coros') AND external_id = ?",
        (user_id, str(external_id))).fetchone()
    return dict(row) if row else None


def speed_chart(series, efforts, cs):
    """{points, marks, cs_y} for a W x H chart of speed over time (one point per pixel column, averaged)."""
    pairs = [(t, v) for t, v in zip(series.get("t") or [], series.get("v") or []) if v is not None]
    if len(pairs) < 2:
        return None
    end = pairs[-1][0] or 1
    top = min(max(v for _, v in pairs), 8.0) * 1.05 or 1
    columns = {}
    for t, v in pairs:
        columns.setdefault(min(W - 1, int(t / end * W)), []).append(min(v, top))
    y = lambda v: round(H - v / top * (H - 6), 1)
    points = " ".join(f"{x},{y(sum(vs) / len(vs))}" for x, vs in sorted(columns.items()))
    marks = [{"x": round(e["at"] / end * W, 1), "w": max(1.5, round(e["seconds"] / end * W, 1))} for e in efforts]
    return {"points": points, "marks": marks, "cs_y": y(cs) if cs and cs < top else None, "w": W, "h": H,
            "minutes": round(end / 60)}


def _projection(series):
    """(w, h, {route point index: (x, y)}) for the route, MAP_W wide, or None without a route."""
    pts = [(i, p) for i, p in enumerate(series.get("ll") or []) if p]
    if len(pts) < 2:
        return None
    lat0 = statistics.fmean(p[0] for _, p in pts)
    k = math.cos(math.radians(lat0))
    xy = [(i, p[1] * k, -p[0]) for i, p in pts]
    min_x, max_x = min(x for _, x, _ in xy), max(x for _, x, _ in xy)
    min_y, max_y = min(y for _, _, y in xy), max(y for _, _, y in xy)
    span = max(max_x - min_x, max_y - min_y) or 1e-9
    scale = (MAP_W - 20) / span
    h = round((max_y - min_y) * scale + 20)
    w = round((max_x - min_x) * scale + 20)
    return w, h, {i: (round((x - min_x) * scale + 10, 1), round((y - min_y) * scale + 10, 1)) for i, x, y in xy}


HEAT_STEPS = 9          # colours on the speed heatmap: cyan (easy) .. magenta (threshold pace) .. yellow (top speed)


def heat_step(v, easy, cs, top):
    """0..HEAT_STEPS-1 for a speed: easy pace or slower is 0, threshold pace the middle, top speed the last."""
    last = HEAT_STEPS - 1
    if not v or not easy or not top or top <= easy:
        return 0
    mid = cs if cs and easy < cs < top else (easy + top) / 2
    if v <= mid:
        f = max(0.0, (v - easy) / (mid - easy)) / 2
    else:
        f = 0.5 + min(1.0, (v - mid) / (top - mid)) / 2
    return round(f * last)


HEAT_TOP = 1.35         # yellow from about mile pace (1.35 x threshold speed): his all-out sprints would squash
                        # reps and races into one colour


def heat_top(cs, vmax):
    """The heatmap's fast end: about mile pace, or his top speed if that's lower (or there's no threshold pace)."""
    if cs and vmax:
        return min(vmax, HEAT_TOP * cs)
    return vmax or (HEAT_TOP * cs if cs else None)


def heat_speed(step, easy, cs, top):
    """The speed a colour stands for: the inverse of heat_step."""
    f = step / (HEAT_STEPS - 1)
    mid = cs if cs and easy < cs < top else (easy + top) / 2
    return easy + 2 * f * (mid - easy) if f <= 0.5 else mid + (2 * f - 1) * (top - mid)


def heat_key(easy, cs, top):
    """The key under the map: a pace under every other colour (slow end, threshold in the middle, fast end), so he
    can read a stretch's pace straight off its colour. The ends are open: easy pace or slower, top pace or faster."""
    if not easy or not top or top <= easy:
        return None
    threshold = speed.pace(cs) if cs and easy < cs < top else ""
    last, ticks = HEAT_STEPS - 1, []
    for s in range(HEAT_STEPS):
        label, note = "", ""
        if s % 2 == 0:
            label = speed.pace(heat_speed(s, easy, cs, top))
            if s == 0:
                label = "≥" + label
            elif s == last:
                label = "≤" + label
            elif s == last // 2 and threshold:
                note = "threshold"
        ticks.append({"step": s, "label": label, "note": note})
    return {"steps": list(range(HEAT_STEPS)), "ticks": ticks, "easy": speed.pace(easy),
            "boundaries": [heat_speed(s + 0.5, easy, cs, top) for s in range(last)],
            "top": speed.pace(top) + "/mi and faster", "threshold": threshold}


def _heat(speeds, proj, easy, cs, top):
    """[{step, points}]: the route in runs of one colour, each route point coloured by the speed since the last."""
    keys = sorted(proj)
    out, run, current = [], [], None
    for a, b in zip(keys, keys[1:]):
        vs = [v for v in speeds[a * speed.LL_STEP:b * speed.LL_STEP + 1] if v is not None]
        step = heat_step(sum(vs) / len(vs) if vs else 0, easy, cs, top)
        if step != current and run:
            out.append({"step": current, "points": " ".join(f"{x},{y}" for x, y in run)})
            run = [run[-1]]
        if not run:
            run = [proj[a]]
        run.append(proj[b])
        current = step
    if len(run) > 1:
        out.append({"step": current, "points": " ".join(f"{x},{y}" for x, y in run)})
    return out


def route_map(series, efforts, easy=None, cs=None, top=None, *, terrain=None):
    """Both pace layers use the same key. Without a pace range just highlight the fast stretches."""
    projected = _projection(series)
    if not projected:
        return None
    w, h, proj = projected
    key = heat_key(easy, cs, top)
    speeds = series.get("v") or []
    heat = _heat(speeds, proj, easy, cs, top) if key else []
    heat_gap = []
    if heat:
        if terrain is None:
            terrain = _terrain(series, efforts, {})
        if terrain.get("adjustable"):
            adjusted = [v * f if v is not None else None for v, f in zip(speeds, terrain["factor"])]
            heat_gap = _heat(adjusted, proj, easy, cs, top)
    times = series.get("t") or []
    path = " ".join(f"{x},{y}" for x, y in proj.values())
    fast = []
    for e in ([] if heat else efforts):
        seg = [proj[i] for i in proj
               if i * speed.LL_STEP < len(times) and e["at"] <= times[i * speed.LL_STEP] <= e["at"] + e["seconds"]]
        if len(seg) > 1:
            fast.append(" ".join(f"{x},{y}" for x, y in seg))
    first, last = list(proj.values())[0], list(proj.values())[-1]
    return {"w": w, "h": h, "path": path, "fast": fast, "heat": heat,
            "heat_gap": heat_gap, "key": key if heat else None, "start": first, "finish": last}


EXPLORE_POINTS = 2400    # samples sent to the run page's graph at most (a 2-hour run: one every 3 seconds)
SMOOTH = 5               # pace on the run page's graph: averaged over 5 seconds (a single GPS reading jumps around)


def _ascent(heights):
    """Sum climbs between turns, ignoring reversals smaller than a metre of watch noise."""
    total = 0
    low = high = None
    for a in heights:
        if a is None or low is None or high - a >= 1:
            if low is not None and high - low >= 1:
                total += high - low
            low = high = a
        else:
            low, high = min(low, a), max(high, a)
    return total + (high - low if low is not None and high - low >= 1 else 0)


def _terrain(series, efforts, model):
    """Full-resolution profile and shared map/graph multipliers. Never change the saved watch stream."""
    times, alts = series.get("t") or [], series.get("a") or []
    if len(alts) != len(times) or sum(a is not None for a in alts) < 2:
        return {}
    heights = list(alts)
    for i in range(1, len(alts) - 1):
        window = alts[i - 1:i + 2]
        if None not in window:
            heights[i] = statistics.median(window)
    gain = _ascent(heights)
    valid = [a for a in heights if a is not None]
    if max(valid) - min(valid) < 1:
        return {"gain": gain}

    # A confirmed late peak belongs to the sprint. Bring the rise forward to
    # the finish and avoid awarding that same climb again on the recovery.
    delayed = speed._delayed_grades(efforts, times, series.get("v") or [], alts, series.get("ll") or [])
    for k in delayed:
        e = efforts[k]
        if e.get("detected_grade", e.get("grade")) != delayed[k]:
            continue
        end = e["at"] + e["seconds"]
        start, finish = bisect_left(times, e["at"]), bisect_left(times, end)
        stop = min(end + 35, efforts[k + 1]["at"] if k + 1 < len(efforts) else math.inf)
        peak = max((i for i in range(finish, bisect_right(times, stop)) if heights[i] is not None),
                   key=heights.__getitem__, default=None)
        if peak is None or heights[start] is None:
            continue
        base, rise = heights[start], heights[peak] - heights[start]
        for i in range(start, peak):
            if heights[i] is not None:
                heights[i] = base + rise * min(1, (times[i] - e["at"]) / e["seconds"])

    grades = [None] * len(times)
    factors = [1.0] * len(times)
    distances = series.get("d") or []

    def local_grades(start, stop):
        # Keep the centred window inside this stretch so sprint credit doesn't
        # bleed into the jog on either side, even with a delayed barometer.
        for i in range(start, stop):
            left = bisect_left(times, times[i] - 6, start, i)
            right = bisect_right(times, times[i] + 6, i, stop) - 1
            if (right >= len(distances) or None in (heights[i], heights[left], heights[right],
                                                   distances[left], distances[right])):
                continue
            metres = distances[right] - distances[left]
            if metres >= 10:
                grade = round(100 * (heights[right] - heights[left]) / metres, 1)
                grades[i] = grade
                if grade > 0:
                    factors[i] = speed.hill_factor({"grade": grade})

    previous = 0
    for e in efforts:
        if e.get("grade") is None or e.get("manual"):
            continue
        # Stored grades include watch lag corrections and explicit overrides.
        factor = speed.flat_factor(e, model.get("flats"), model.get("vmax")) if speed.uphill(e) else 1.0
        start, stop = bisect_left(times, e["at"]), bisect_right(times, e["at"] + e["seconds"])
        local_grades(previous, start)
        for i in range(start, stop):
            grades[i], factors[i] = e["grade"], factor
        previous = stop
    local_grades(previous, len(times))
    return {"a": heights, "g": grades, "factor": factors, "gain": gain, "adjustable": max(factors) > 1}


def explore(db, user_id, external_id, races=None, *, pace_unit="mi"):
    """Include the interactive graph using the same watch data and model as the map."""
    return detail(db, user_id, external_id, races, pace_unit=pace_unit, interactive=True)


def _explore(r, series, terrain):
    times, speeds = series.get("t") or [], series.get("v") or []
    dists, hrs = series.get("d") or [], series.get("hr") or []
    n = len(times)
    if n < 2:
        return dict(r, samples=None)
    # 5-second average speed at each sample (from the distance stream where there is one: steadier than speed)
    smooth = []
    j = 0
    for i in range(n):
        while times[i] - times[j] > SMOOTH:
            j += 1
        if i > j and dists[i] is not None and dists[j] is not None and times[i] > times[j]:
            smooth.append((dists[i] - dists[j]) / (times[i] - times[j]))
        else:
            smooth.append(speeds[i] or 0.0)
    projected = _projection(series)
    proj = projected[2] if projected else {}
    keys = sorted(proj)
    step = max(1, math.ceil(n / EXPLORE_POINTS))
    out = {"t": [], "d": [], "v": [], "hr": [], "x": [], "y": []}
    if "a" in terrain:
        out.update(a=[], g=[], vg=[])
    k = 0
    for i in range(0, n, step):
        out["t"].append(times[i])
        out["d"].append(round(dists[i], 1) if dists[i] is not None else None)
        out["v"].append(round(min(smooth[i], 9.0), 2))
        if "a" in terrain:
            a = terrain["a"][i]
            out["a"].append(round(a, 1) if a is not None else None)
            out["g"].append(terrain["g"][i])
            out["vg"].append(round(min(smooth[i], 9.0) * terrain["factor"][i], 2))
        out["hr"].append(hrs[i] if i < len(hrs) else None)
        if keys:
            while k + 1 < len(keys) and keys[k + 1] * speed.LL_STEP <= i:
                k += 1
            x, y = proj[keys[k]]
            out["x"].append(x)
            out["y"].append(y)
    cs = None
    if r.get("cs_pace"):
        minutes, seconds = r["cs_pace"].split(":")
        cs = round(speed.METERS_PER_MILE / (int(minutes) * 60 + int(seconds)), 3)
    stretches = [{"n": e["n"], "at": e["at"], "seconds": e["seconds"], "label": f"{e['metres']:,} m in {e['time']}"}
                 for e in r["efforts"] if not e.get("manual")]
    return dict(r, samples=out, cs=cs, stretches=stretches, adjustable=out.get("vg", out["v"]) != out["v"],
                map_size=[projected[0], projected[1]] if projected else None)


def _grade_groups(efforts):
    out = []
    first = 1
    for g in speed.groups(efforts):
        items = g["items"]
        last = first + len(items) - 1
        if not items[0].get("manual"):
            out.append(dict(key=speed.grade_key(g), first=first, last=last, text=speed.describe(g),
                            value=items[0]["grade"] if "detected_grade" in items[0] else None))
        first = last + 1
    return out


def detail(db, user_id, external_id, races=None, *, pace_unit="mi", interactive=False):
    workout = _workout(db, user_id, external_id)
    speed.ensure(db)
    row = db.connect().execute("SELECT * FROM tr_run_speed WHERE user_id = ? AND external_id = ?",
                               (user_id, str(external_id))).fetchone()
    if not workout and not row:
        return None
    workout = workout or {}
    row = dict(row) if row else {}
    if row.get("series") and row["version"] < speed.VERSION:
        # A run can be opened before the background refresh reaches it.
        _, row = speed._store(db, user_id, external_id, row["day"], row["series"], speed.easy_speed(db, user_id))
        db._commit()
    series = speed.unpack(row.get("series") or "")
    efforts = json.loads(row.get("efforts_json") or "[]")
    for a, b in zip(efforts, efforts[1:]):
        a["rest"] = b["at"] - (a["at"] + a["seconds"])
    day = date.fromisoformat(row.get("day") or str(workout.get("started_at") or "")[:10] or clock.today().isoformat())
    runs = speed._rows(db, user_id, day - timedelta(weeks=speed.FIT_WEEKS))
    model = speed.model_at(runs, day, races)
    hist = json.loads(row.get("hist_json") or "{}")
    from . import run_supplements
    added = run_supplements.totals_for_run(db, user_id, external_id) if workout else {}
    measured = efforts
    hist, efforts = run_supplements.scoring(hist, measured, added)
    used, near = speed.run_load(hist, efforts, model)
    hr = [h for h in series.get("hr") or [] if h]
    distance = workout.get("distance_meters") or 0
    moving = workout.get("moving_time_seconds") or 0
    def stats(m, t):
        return dict(miles=round(m / speed.METERS_PER_MILE, 2), moving=speed.clock(t) if t else "",
                    pace=speed.pace(m / t) if m and t else "")

    watch = stats(distance, moving)
    extra = stats(added.get("metres", 0), added.get("seconds", 0))
    for s in added.get("segments", []):
        s.update(stats(s["metres"], s["seconds"]))
        n = s["reps"] or 1
        s["elapsed"] = speed.clock(n * s["seconds"] + (n - 1) * s["rest_seconds"])
    distance += added.get("metres", 0)
    moving += added.get("seconds", 0)
    bests = json.loads(row.get("bests_json") or "{}")
    terrain = _terrain(series, measured, model)
    gain = workout.get("elevation_gain_meters")
    if gain is None:
        gain = terrain.get("gain")
    unit, scale = ("m", 1) if pace_unit == "km" else ("ft", 1 / 0.3048)
    r = {
        "elevation_gain": f"+{round(gain * scale):,} {unit}" if gain is not None else None,
        "elevation_unit": unit,
        "id": str(external_id), "title": workout.get("title") or "Run", "day": day,
        "time": (workout.get("started_at_local") or "")[11:16],
        **stats(distance, moving), "watch": watch, "added": extra, "added_segments": added.get("segments", []),
        "watch_elapsed": speed.clock(workout["elapsed_time_seconds"]) if workout.get("elapsed_time_seconds") else "",
        "added_elapsed": speed.clock(added.get("elapsed", 0)), "near_sprint_metres": round(near),
        "avg_hr": round(workout["average_heartrate"]) if workout.get("average_heartrate") else None,
        "max_hr": max(hr) if hr else (round(workout["max_heartrate"]) if workout.get("max_heartrate") else None),
        "groups": [dict(g, text=speed.describe(g)) for g in speed.groups(efforts)],
        "grade_groups": _grade_groups(efforts) if series else [],
        "efforts": [dict(e, n=i + 1, pace=speed.pace(e["avg_mps"]), top_pace="" if e.get("manual") else speed.pace(e["top_mps"]),
                         time=speed.clock(e["seconds"]), rest_text=speed.clock(e["rest"]) if e.get("rest") else "",
                         hill=speed.hill_view(e, model))
                    for i, e in enumerate(efforts)],
        "hill_reps": sum(1 for e in efforts if speed.uphill(e) or speed.downhill(e)),
        "speed_work": round(used) if used is not None else None,
        "tanks": round(used / model["d_prime"], 1) if used and model["d_prime"] else None,
        "cs_pace": speed.pace(model["cs"]), "top_pace": speed.pace(row.get("best5_mps")),
        "bests": [{"name": speed.DISTANCE_NAMES.get(d, d), "time": speed.clock(t), "pace": speed.pace(float(d) / t)}
                  for d, t in sorted(bests.items(), key=lambda x: float(x[0]))],
        "chart": speed_chart(series, measured, model["cs"]),
        "map": route_map(series, measured, easy=speed.easy_speed(db, user_id, day), cs=model["cs"],
                         top=heat_top(model["cs"], model["vmax"] or row.get("best5_mps")), terrain=terrain),
        "has_series": bool(series),
        "pace_fit_policy": row.get("pace_fit_policy") or "auto",
        "pace_fit_excluded": speed.fit_excluded(row),
        "net_elevation_m": row.get("net_elevation_m"), "net_grade_pct": row.get("net_grade_pct"),
        "strava_url": f"https://www.strava.com/activities/{external_id}",
    }
    return _explore(r, series, terrain) if interactive else r
