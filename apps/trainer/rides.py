"""Rides in Trainer (docs/bike_plan.md, steps 1-2): each ride's second-by-second data, and its page.

A ride's data comes from its COROS FIT file (coros.add_to_log keeps it as it arrives, with power and cadence for
Zwift rides that reach COROS) or, for a ride only Strava has, from Strava's streams the first time its page is
opened. It is kept in its own table so the running speed analysis (speed.py) never sees rides.

The page: distance, time, speed and heart rate; outdoors, the route coloured by speed (slow to fast for this ride);
with power (Zwift), a power graph with the watch laps' average power, average and normalized power and the best
5- and 20-minute power; and time in heart-rate zones.
"""

import base64
import json
import math
import statistics
import zlib
from datetime import date

from . import analysis, runpage, speed

METERS_PER_MILE = 1609.344
MPH = 2.236936
RIDE_TYPES = ("ride", "virtualride", "ebikeride", "gravelride", "mountainbikeride")
W, H = 600, 170
ZONES = ((0.6, "Easy"), (0.7, "Steady"), (0.8, "Tempo"), (0.9, "Threshold"), (9.0, "Hard"))  # share of max HR

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_ride_series (
    user_id INTEGER, external_id TEXT, day TEXT, series TEXT DEFAULT '', PRIMARY KEY (user_id, external_id))"""


def ensure(db):
    conn = db.connect()
    conn.execute(SCHEMA)
    return conn


def is_ride(activity_type):
    return (activity_type or "").lower() in RIDE_TYPES


def pack(streams):
    """Strava-style streams (time, velocity_smooth, distance, heartrate, latlng, watts, cadence, laps) -> compact
    text, the same shape as speed.pack plus power (w) and cadence (c)."""
    get = lambda k: (streams.get(k) or {}).get("data") or [] if isinstance(streams.get(k), dict) else []
    times = get("time")
    n = len(times)
    fit = lambda values: (values + [None] * n)[:n] if values else []
    series = {"t": [int(t) for t in times],
              "v": [None if v is None else round(v * 100) for v in fit(get("velocity_smooth"))],
              "d": [None if d is None else round(d * 10) for d in fit(get("distance"))],
              "hr": [None if h is None else int(h) for h in fit(get("heartrate"))],
              "w": [None if w is None else int(w) for w in fit(get("watts"))],
              "c": [None if c is None else int(c) for c in fit(get("cadence"))],
              "ll": [[round(p[0], 5), round(p[1], 5)] if p else None for p in get("latlng")[::speed.LL_STEP]],
              "laps": streams.get("laps") if isinstance(streams.get("laps"), list) else []}
    return base64.b64encode(zlib.compress(json.dumps(series, separators=(",", ":")).encode(), 9)).decode()


def unpack(text):
    if not text:
        return {}
    s = json.loads(zlib.decompress(base64.b64decode(text)))
    return {"t": s["t"], "v": [None if v is None else v / 100 for v in s["v"]],
            "d": [None if d is None else d / 10 for d in s["d"]], "hr": s.get("hr") or [], "w": s.get("w") or [],
            "c": s.get("c") or [], "ll": s.get("ll") or [], "laps": s.get("laps") or []}


def keep(db, user_id, external_id, day, streams):
    conn = ensure(db)
    conn.execute("INSERT OR REPLACE INTO tr_ride_series (user_id, external_id, day, series) VALUES (?, ?, ?, ?)",
                 (user_id, str(external_id), str(day)[:10], pack(streams)))
    db._commit()


def series_for(db, user_id, external_id):
    row = ensure(db).execute("SELECT series FROM tr_ride_series WHERE user_id = ? AND external_id = ?",
                             (user_id, str(external_id))).fetchone()
    return unpack(row["series"]) if row and row["series"] else None


def from_strava(sync, user_id, external_id, day):
    """A ride only Strava has: read its streams once (shown to him only, under Strava's terms) and keep them."""
    from .strava import API

    data = sync.call(f"{API}/activities/{external_id}/streams?keys=time,velocity_smooth,distance,heartrate,latlng,"
                     "watts,cadence&key_by_type=true", token=sync._token(user_id))
    keep(sync.db, user_id, external_id, day, data if isinstance(data, dict) else {})
    return series_for(sync.db, user_id, external_id)


# ---------------------------------------------------------------- numbers


def _rolling_best(times, values, seconds):
    """Best average over `seconds` (by time, gaps count as nothing done), or None when the ride is shorter."""
    pts = [(t, v) for t, v in zip(times, values) if v is not None]
    if not pts or pts[-1][0] - pts[0][0] < seconds:
        return None
    best, j, total = 0.0, 0, 0.0
    for i, (t, v) in enumerate(pts):
        total += v
        while pts[j][0] <= t - seconds:
            total -= pts[j][1]
            j += 1
        if t - pts[0][0] >= seconds - 1:
            best = max(best, total / (i - j + 1))
    return round(best)


def normalized_power(times, watts):
    """Normalized power: the fourth-power mean of 30-second average power (Coggan): what a variable ride cost,
    as steady watts."""
    pts = [(t, w) for t, w in zip(times, watts) if w is not None]
    if len(pts) < 60:
        return None
    rolled, window, total = [], [], 0.0
    for t, w in pts:
        window.append((t, w))
        total += w
        while window[0][0] <= t - 30:
            total -= window.pop(0)[1]
        rolled.append(total / len(window))
    return round(statistics.fmean(x ** 4 for x in rolled[29:] or rolled) ** 0.25)


def hr_zones(times, hrs, max_hr):
    """[{name, minutes, share}] of time in each heart-rate zone (by share of his max heart rate)."""
    seconds = [0.0] * len(ZONES)
    pts = [(t, h) for t, h in zip(times, hrs) if h]
    for (t, h), (t2, _) in zip(pts, pts[1:]):
        gap = min(t2 - t, 10)
        for k, (upper, _) in enumerate(ZONES):
            if h / max_hr < upper:
                seconds[k] += gap
                break
    total = sum(seconds) or 1
    low = 0
    out = []
    for (upper, name), s in zip(ZONES, seconds):
        top = f"{round(upper * max_hr)}" if upper < 9 else ""
        out.append({"name": name, "minutes": round(s / 60), "share": round(100 * s / total),
                    "range": f"{low}-{top}" if top else f"{low}+"})
        low = round(upper * max_hr)
    return out


def power_chart(series, laps):
    """{points, laps, w, h, top} for a chart of 10-second average power over the ride."""
    pairs = [(t, w) for t, w in zip(series.get("t") or [], series.get("w") or []) if w is not None]
    if len(pairs) < 60:
        return None
    end = pairs[-1][0] or 1
    columns = {}
    for t, w in pairs:
        columns.setdefault(min(W - 1, int(t / end * W)), []).append(w)
    smooth = {x: sum(ws) / len(ws) for x, ws in columns.items()}
    top = max(smooth.values()) * 1.1 or 1
    y = lambda w: round(H - w / top * (H - 6), 1)
    points = " ".join(f"{x},{y(w)}" for x, w in sorted(smooth.items()))
    marks = [{"x": round(l["start"] / end * W, 1), "w": max(1.5, round(l["seconds"] / end * W, 1)),
              "watts": l.get("watts")} for l in laps if l.get("seconds")]
    return {"points": points, "marks": marks, "w": W, "h": H, "top": round(top / 1.1), "minutes": round(end / 60)}


def laps_with_power(series):
    times, watts, hrs = series.get("t") or [], series.get("w") or [], series.get("hr") or []
    out = []
    for lap in series.get("laps") or []:
        start, seconds = lap.get("start") or 0, lap.get("seconds") or 0
        inside = [k for k, t in enumerate(times) if start <= t < start + seconds]
        ws = [watts[k] for k in inside if k < len(watts) and watts[k] is not None]
        hs = [hrs[k] for k in inside if k < len(hrs) and hrs[k]]
        out.append({"start": start, "seconds": seconds, "minutes": speed.clock(seconds),
                    "watts": round(statistics.fmean(ws)) if ws else None,
                    "hr": round(statistics.fmean(hs)) if hs else None,
                    "miles": round((lap.get("metres") or 0) / METERS_PER_MILE, 1)})
    return out if len(out) > 1 else []


def speed_map(series):
    """The route coloured by speed for this ride: its slow end (10th percentile while moving) to its fast end (95th),
    with a key in mph."""
    moving = sorted(v for v in series.get("v") or [] if v and v > 1.5)
    if len(moving) < 60:
        return runpage.route_map(series, [])
    easy, top = moving[len(moving) // 10], moving[int(len(moving) * 0.95)]
    m = runpage.route_map(series, [], easy, None, top)
    if m and m.get("heat"):
        ticks = []
        for s in range(runpage.HEAT_STEPS):
            label = f"{runpage.heat_speed(s, easy, None, top) * MPH:.0f}" if s % 2 == 0 else ""
            if s == 0:
                label = "≤" + label
            elif s == runpage.HEAT_STEPS - 1:
                label = "≥" + label
            ticks.append({"step": s, "label": label, "note": ""})
        m["key"] = {"steps": list(range(runpage.HEAT_STEPS)), "ticks": ticks, "unit": "mph"}
    return m


def recent(db, user_id, weeks=12, today=None):
    """{weeks: [{monday, rides, miles, hours}], rides: [...]} for his rides in the last `weeks` weeks, newest first."""
    from datetime import timedelta

    from . import clock, strava

    today = today or clock.today()
    since = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    strava.Sync(db)._conn()  # the log's extra columns
    rows = db.connect().execute(
        f"""SELECT external_id, title, activity_type, started_at, started_at_local, distance_meters,
                   moving_time_seconds, average_heartrate, source
            FROM trainer_imported_workouts
            WHERE user_id = ? AND lower(activity_type) IN ({",".join("?" * len(RIDE_TYPES))})
              AND substr(started_at, 1, 10) >= ? AND COALESCE(strava_deleted_at, '') = ''
            ORDER BY COALESCE(NULLIF(started_at_local, ''), started_at) DESC""",
        (user_id, *RIDE_TYPES, since.isoformat())).fetchall()
    out, weekly = [], {}
    for r in rows:
        day = date.fromisoformat(str(r["started_at"])[:10])
        moving = r["moving_time_seconds"] or 0
        miles = (r["distance_meters"] or 0) / METERS_PER_MILE
        out.append({"id": r["external_id"], "title": r["title"] or "Ride", "day": day,
                    "virtual": (r["activity_type"] or "").lower() == "virtualride", "miles": round(miles, 1),
                    "moving": speed.clock(moving), "mph": round(miles / moving * 3600, 1) if moving else None,
                    "avg_hr": round(r["average_heartrate"]) if r["average_heartrate"] else None,
                    "url": f"/apps/trainer/ride/{r['external_id']}" if str(r["external_id"]).isalnum() else ""})
        w = weekly.setdefault(day - timedelta(days=day.weekday()), {"rides": 0, "miles": 0.0, "seconds": 0})
        w["rides"] += 1
        w["miles"] += miles
        w["seconds"] += moving
    monday = today - timedelta(days=today.weekday())
    weeks_out = []
    for k in range(weeks):
        m = monday - timedelta(weeks=k)
        w = weekly.get(m, {"rides": 0, "miles": 0.0, "seconds": 0})
        weeks_out.append({"monday": m, "rides": w["rides"], "miles": round(w["miles"], 1),
                          "hours": round(w["seconds"] / 3600, 1)})
    return {"rides": out, "weeks": weeks_out}


def detail(db, user_id, external_id, sync=None):
    """Everything the ride page shows, or None when it isn't a ride in his log."""
    w = runpage._workout(db, user_id, external_id)
    if not w or not is_ride(w["activity_type"]):
        return None
    day = date.fromisoformat(str(w.get("started_at_local") or w["started_at"])[:10])
    series = series_for(db, user_id, external_id)
    problem = ""
    if series is None and w["source"] == "strava" and sync is not None:
        try:
            series = from_strava(sync, user_id, external_id, day)
        except Exception as exc:  # shown on the page; the summary still is
            problem = f"Couldn't read the ride's details from Strava: {exc}"
    series = series or {}
    times = series.get("t") or []
    virtual = (w["activity_type"] or "").lower() == "virtualride" or not any(series.get("ll") or [])
    max_hr = analysis._max_hr(analysis._rows(db, user_id, date(day.year - 1, day.month, 1)))
    watts = series.get("w") or []
    has_power = sum(1 for x in watts if x) > 60
    laps = laps_with_power(series)
    moving = w["moving_time_seconds"] or 0
    return {
        "id": str(external_id), "title": w["title"] or "Ride", "day": day, "source": w["source"],
        "time": str(w.get("started_at_local") or "")[11:16], "virtual": virtual,
        "miles": round((w["distance_meters"] or 0) / METERS_PER_MILE, 1), "moving": speed.clock(moving),
        "mph": round((w["distance_meters"] or 0) / moving * MPH, 1) if moving else None,
        "climb_ft": round((w["elevation_gain_meters"] or 0) * 3.28084) if w["elevation_gain_meters"] else None,
        "avg_hr": round(w["average_heartrate"]) if w["average_heartrate"] else None,
        "max_hr": round(w["max_heartrate"]) if w["max_heartrate"] else None,
        "power": {"avg": round(statistics.fmean(x for x in watts if x is not None)),
                  "np": normalized_power(times, watts), "max": max(x for x in watts if x is not None),
                  "best5": _rolling_best(times, watts, 300), "best20": _rolling_best(times, watts, 1200)}
        if has_power else None,
        "cadence": round(statistics.fmean(c for c in series.get("c") if c)) if any(series.get("c") or []) else None,
        "chart": power_chart(series, laps) if has_power else None,
        "laps": laps, "map": None if virtual else speed_map(series),
        "zones": hr_zones(times, series.get("hr") or [], max_hr) if any(series.get("hr") or []) else [],
        "max_hr_used": round(max_hr), "has_series": bool(times), "problem": problem,
    }
