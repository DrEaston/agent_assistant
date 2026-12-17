"""Sprint / Intensity Load Score v1 outputs for every stored watch run (capstone action #57, Studio #189).

One row per eligible run in tr_sprint_load_v1, with six outputs:

- hard_efforts: the hard efforts (6 s to 3 min) the frozen v13 detector (capstone_v13.find_efforts) finds; the row
  keeps the count and the efforts themselves (start, seconds, metres, speeds, kind, grade);
- sprint_count: how many of them ran at sprint grade (legload.FAST_RATIO, 1.3 x easy speed, flat-equivalent);
- peak_effort_seconds: the longest of them;
- anaerobic_load_m: metres run "ahead of" critical speed (speed.d_prime_used: the work above threshold that draws on
  D', the anaerobic reserve), with critical speed fitted from his watch runs up to that day. None when no critical
  speed can be fitted yet (missing is not zero, as in stimulus-v1);
- leg_stress: legload's leg load (seconds x (flat-equivalent speed / easy speed - 1)^2 per hard effort);
- recovery_warning: a next-day warning when leg stress or anaerobic load is at least 1.5 x the middle of his
  previous 28 days of watch runs (needs 3 earlier runs with some), with the reason. It's a guide set by hand, not
  validated against how he feels (the capstone dropped that claim).

Eligible runs: runs from his watch (COROS, or FIT files he gave Dieter) with a saved second-by-second series.
Strava API copies are never read, and no anchor (easy speed, critical speed) comes from them: the capstone's
research uses watch, Zepp and synthetic data only. Every number is an estimate with frozen rules under VERSION;
changing a rule means a new version. Nothing here shows on a page or changes weekly load.

Rebuild everything with rebuild(db, user_id) (the trainer_sprint_load tool's rebuild option, or
`python -m apps.trainer.sprint_load <database> <user id>` against a copy of the data).
"""

from datetime import date, datetime, timedelta, timezone
import json
import statistics
import sys

from . import capstone_v13, legload, source_policy, speed

VERSION = "sprint-load-v1"
WATCH_SOURCES = ("coros", "fit")
RUN_TYPES = ("Run", "TrailRun", "VirtualRun", "TrackRun")
RECENT_DAYS = 28          # the warning compares with the 28 days before
WARN_RATIO = legload.HIGH_RATIO   # 1.5 x the middle of recent runs
MIN_HISTORY = legload.MIN_HISTORY  # 3 earlier runs with some load
EFFORT_KEYS = ("at", "seconds", "metres", "avg_mps", "top_mps", "kind", "grade")

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_sprint_load_v1 (
    user_id INTEGER NOT NULL, external_id TEXT NOT NULL, day TEXT NOT NULL, source TEXT DEFAULT '',
    version TEXT DEFAULT '', hard_efforts INTEGER DEFAULT 0, efforts_json TEXT DEFAULT '[]',
    sprint_count INTEGER DEFAULT 0, peak_effort_seconds INTEGER DEFAULT 0, anaerobic_load_m REAL,
    leg_stress REAL DEFAULT 0, recovery_warning INTEGER DEFAULT 0, warning_reason TEXT DEFAULT '',
    easy_mps REAL, critical_speed REAL, missing_json TEXT DEFAULT '[]', computed_at TEXT DEFAULT '',
    PRIMARY KEY (user_id, external_id))"""
FIELDS = ("hard_efforts", "sprint_count", "peak_effort_seconds", "anaerobic_load_m", "leg_stress",
          "recovery_warning")


def ensure(db):
    """Make the table on first use (never at import: live, the database is restored after loading)."""
    db.connect().execute(SCHEMA)


# ---------------------------------------------------------------- one run


def outputs(series, easy_mps, cs=None):
    """The five per-run outputs (all but the warning) from one run's unpacked series ({"t", "v", "d", "a", "laps"}).

    easy_mps: his easy speed then; cs: his critical speed then (None when unknown). Returns {hard_efforts,
    efforts, sprint_count, peak_effort_seconds, anaerobic_load_m, leg_stress, missing}; None without a series."""
    times, speeds = series.get("t") or [], series.get("v") or []
    if not times or not speeds:
        return None
    efforts, _ = capstone_v13.find_efforts(times, speeds, series.get("d"), easy_mps, series.get("laps"))
    speed.add_grades(efforts, times, speeds, series.get("a"))
    hard = sorted((e for e in efforts if legload.MIN_SECONDS <= e["seconds"] <= legload.MAX_SECONDS),
                  key=lambda e: e.get("at", 0))
    scored = legload.score(hard, easy_mps)
    sprints = [e for e in hard if easy_mps and legload.flat_speed(e) >= legload.FAST_RATIO * easy_mps]
    missing = []
    if not easy_mps:
        missing.append("easy_speed")
    anaerobic = None
    if cs:
        anaerobic = round(speed.d_prime_used(speed.histogram(times, speeds), cs), 1)
    else:
        missing.append("critical_speed")
    return {"hard_efforts": scored["hard_efforts"],
            "efforts": [{k: e[k] for k in EFFORT_KEYS if k in e} for e in hard],
            "sprint_count": len(sprints), "peak_effort_seconds": int(scored["peak_seconds"]),
            "anaerobic_load_m": anaerobic, "leg_stress": scored["leg_load"], "missing": missing}


def _high(value, earlier):
    past = [x for x in earlier if x and x > 0]
    return bool(value) and len(past) >= MIN_HISTORY and value >= WARN_RATIO * statistics.median(past)


def warning(leg_stress, anaerobic, earlier_leg, earlier_anaerobic):
    """(True/False, reason): next-day recovery warning when this run's leg stress or anaerobic load is at least
    1.5 x the middle of his earlier runs' (needs 3 earlier runs with some). earlier_*: the values from the 28 days
    before."""
    reasons = []
    if _high(leg_stress, earlier_leg):
        reasons.append("leg stress at least 1.5 x the middle of the last 28 days")
    if anaerobic is not None and _high(anaerobic, earlier_anaerobic):
        reasons.append("anaerobic load at least 1.5 x the middle of the last 28 days")
    if reasons:
        return True, "; ".join(reasons)
    if len([x for x in earlier_leg if x and x > 0]) < MIN_HISTORY:
        return False, "fewer than 3 earlier runs with hard efforts in the last 28 days"
    return False, ""


# ---------------------------------------------------------------- all runs


def eligible(db, user_id):
    """Stored watch runs with a saved series, oldest first: [{external_id, day, source, series}]. Strava rows are
    never returned."""
    from . import strava

    speed.ensure(db)
    strava.Sync(db)._conn()
    rows = db.connect().execute(
        f"SELECT w.external_id, w.source, w.activity_type, s.day, s.series FROM trainer_imported_workouts w "
        f"JOIN tr_run_speed s ON s.user_id = w.user_id AND s.external_id = w.external_id "
        f"WHERE w.user_id = ? AND lower(COALESCE(w.source, '')) IN ({', '.join('?' * len(WATCH_SOURCES))}) "
        f"AND COALESCE(s.series, '') != '' ORDER BY s.day, w.started_at_local, w.external_id",
        (user_id, *WATCH_SOURCES)).fetchall()
    return [dict(r) for r in rows
            if r["activity_type"] in RUN_TYPES and source_policy.allows(r["source"], "owner_calculation")]


def _anchors(runs, day):
    """(easy speed, critical speed) from his watch runs up to and including that day (26 weeks), so no run is
    scored with anything it came before. Easy speed: the middle of the slower half of their usual speeds."""
    start = day - timedelta(weeks=speed.FIT_WEEKS)
    usual = sorted(r["usual"] for r in runs if start < r["day"] <= day and r.get("usual"))
    easy = statistics.median(usual[:max(1, len(usual) // 2)]) if usual else None
    model = speed.model_at(runs, day)
    return easy, model.get("cs")


def rebuild(db, user_id, now=None):
    """Work out every eligible run's row again and save them (only this table changes). Returns {version, runs,
    warnings, missing_critical_speed}."""
    ensure(db)
    runs = eligible(db, user_id)
    ids = {r["external_id"] for r in runs}
    watch = [r for r in speed._rows(db, user_id, date(1990, 1, 1)) if r["id"] in ids]
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    conn = db.connect()
    conn.execute("DELETE FROM tr_sprint_load_v1 WHERE user_id = ?", (user_id,))
    done, history = [], []
    for r in runs:
        day = date.fromisoformat(r["day"])
        easy, cs = _anchors(watch, day)
        got = outputs(speed.unpack(r["series"]), easy, cs)
        if got is None:
            continue
        since = day - timedelta(days=RECENT_DAYS)
        earlier = [h for h in history if since <= h["day"] < day]
        warn, reason = warning(got["leg_stress"], got["anaerobic_load_m"], [h["leg"] for h in earlier],
                               [h["anaerobic"] for h in earlier])
        conn.execute(
            "INSERT OR REPLACE INTO tr_sprint_load_v1 (user_id, external_id, day, source, version, hard_efforts, "
            "efforts_json, sprint_count, peak_effort_seconds, anaerobic_load_m, leg_stress, recovery_warning, "
            "warning_reason, easy_mps, critical_speed, missing_json, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, r["external_id"], r["day"], r["source"], VERSION, got["hard_efforts"],
             json.dumps(got["efforts"]), got["sprint_count"], got["peak_effort_seconds"], got["anaerobic_load_m"],
             got["leg_stress"], int(warn), reason, easy, cs, json.dumps(got["missing"]), stamp))
        history.append({"day": day, "leg": got["leg_stress"], "anaerobic": got["anaerobic_load_m"]})
        done.append((warn, got["anaerobic_load_m"]))
    db._commit()
    return {"version": VERSION, "runs": len(done), "warnings": sum(1 for w, _ in done if w),
            "missing_critical_speed": sum(1 for _, a in done if a is None)}


def rows(db, user_id, since=None, until=None, run_id=None):
    """Saved rows, oldest first, each with its efforts list and missing anchors decoded."""
    ensure(db)
    sql, args = "SELECT * FROM tr_sprint_load_v1 WHERE user_id = ?", [user_id]
    if run_id:
        sql, args = sql + " AND external_id = ?", args + [str(run_id)]
    if since:
        sql, args = sql + " AND day >= ?", args + [str(since)]
    if until:
        sql, args = sql + " AND day <= ?", args + [str(until)]
    out = []
    for r in db.connect().execute(sql + " ORDER BY day, external_id", args).fetchall():
        row = dict(r)
        row["efforts"] = json.loads(row.pop("efforts_json") or "[]")
        row["missing"] = json.loads(row.pop("missing_json") or "[]")
        row["recovery_warning"] = bool(row["recovery_warning"])
        row.pop("user_id", None)
        out.append(row)
    return out


def stale(db, user_id):
    """True when some eligible run has no current row (a new run came in, or the version changed)."""
    ensure(db)
    have = {r["external_id"] for r in db.connect().execute(
        "SELECT external_id FROM tr_sprint_load_v1 WHERE user_id = ? AND version = ?", (user_id, VERSION))}
    return any(r["external_id"] not in have for r in eligible(db, user_id))


def refresh(db, user_id):
    """Score new watch runs as they arrive (Studio #256): rebuild only when a run has no current row. Returns the
    rebuild's counts, or None when nothing was new."""
    return rebuild(db, user_id) if stale(db, user_id) else None


def main(argv):
    """python -m apps.trainer.sprint_load <database path> <user id>: rebuild every row and print the counts."""
    from database import Database

    if len(argv) != 2:
        print("usage: python -m apps.trainer.sprint_load <database path> <user id>")
        return 2
    print(json.dumps(rebuild(Database(argv[0]), int(argv[1]))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
