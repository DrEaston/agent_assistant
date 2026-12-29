"""Owner-entered running, separate from provider records and measured performance."""
import math
import re
from datetime import date

from . import sessions, source_policy

MILE = 1609.344
UNITS = {"metres": 1, "km": 1000, "miles": MILE}
PLACEMENTS = ("prepend", "middle", "append")


def _conn(db):
    conn = db.connect()
    conn.execute("""CREATE TABLE IF NOT EXISTS tr_run_supplements (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, external_id TEXT NOT NULL,
        placement TEXT NOT NULL, metres REAL NOT NULL, seconds REAL NOT NULL, reps INTEGER,
        rest_seconds REAL NOT NULL, label TEXT NOT NULL, notes TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    conn.execute("CREATE INDEX IF NOT EXISTS tr_supp_owner ON tr_run_supplements(user_id,external_id)")
    return conn


def _number(x, zero=False):
    if type(x) not in (int, float) or not (0 <= x <= 1e9) or (not zero and not x):
        raise ValueError("Use a positive number (rest may be zero).")
    return x


def _clock(x):
    if not isinstance(x, str) or not re.fullmatch(r"[0-9]{1,6}:[0-5][0-9]", x):
        raise ValueError("Use M:SS for duration or pace per mile.")
    return _number(int(x[:-3]) * 60 + int(x[-2:]))


def normalize(segment):
    if not isinstance(segment, dict) or segment.keys() - UNITS.keys() - {
            "seconds", "duration", "pace", "reps", "rest_seconds", "label", "notes", "placement"}:
        raise ValueError("Unknown segment field.")
    units = UNITS.keys() & segment.keys()
    times = {"seconds", "duration"} & segment.keys()
    if len(units) > 1 or len(times) > 1 or bool(units) + bool(times) + ("pace" in segment) != 2:
        raise ValueError("Give two of distance, time and pace, using one unit each.")
    reps = segment.get("reps")
    if "reps" in segment:
        if type(reps) is not int or not 1 <= reps <= 1000 or not units:
            raise ValueError("Give a distance and 1 to 1000 whole repetitions.")
    elif "rest_seconds" in segment:
        raise ValueError("Rest applies only between repetitions.")
    placement = segment.get("placement", "append")
    if placement not in PLACEMENTS:
        raise ValueError("Choose prepend, middle or append.")
    metres = sum(_number(segment[k]) * UNITS[k] for k in units)
    seconds = (_clock(segment["duration"]) if "duration" in segment else
               _number(segment["seconds"]) if times else 0)
    if "pace" in segment:
        pace = _clock(segment["pace"])
        if units:
            seconds = metres / MILE * pace
        else:
            metres = seconds / pace * MILE
    velocity = _number(metres) / _number(seconds)
    if not velocity or not math.isfinite(velocity) or not math.isfinite(MILE / velocity):
        raise ValueError("Invalid speed.")
    return (placement, metres, seconds, reps, _number(segment.get("rest_seconds", 0), True),
            str(segment.get("label") or ""), str(segment.get("notes") or ""))


def select(db, user, args, use="owner_calculation"):
    """Eligible live copies, ordered by local start. Never guess among date matches."""
    if sum(bool(args.get(k)) for k in ("run_id", "date", "latest")) != 1 or (
            args.get("time") and not args.get("date")) or type(args.get("latest", False)) is not bool:
        raise ValueError("Choose run_id, date with optional local time, or latest=true.")
    clause, sources = source_policy.sql_filter(use)
    params = [user, *sources]
    local = "COALESCE(NULLIF(started_at_local,''), started_at)"
    if args.get("run_id"):
        key = str(args["run_id"])
        ids = sessions.aliases(db, user).get(key, {key})
        clause += " AND external_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    elif args.get("date"):
        clause += f" AND substr({local},1,10)=?"
        params.append(date.fromisoformat(str(args["date"])).isoformat())
        if args.get("time"):
            clause += f" AND substr({local},12,5)=?"
            params.append(str(args["time"]))
    rows = db.connect().execute(
        f"""SELECT external_id AS run_id, source, {local} AS start FROM trainer_imported_workouts
            WHERE user_id=? AND {clause} AND source IN ('coros','strava')
            AND COALESCE(strava_deleted_at,'')='' AND lower(COALESCE(NULLIF(workout_category,''),activity_type)) LIKE '%run%'
            ORDER BY start DESC, id DESC""", params).fetchall()
    if not rows:
        raise ValueError("No eligible synced run found.")
    aliases = sessions.aliases(db, user)
    live = {str(r["run_id"]) for r in rows if r["source"] == "coros"}
    choices = [dict(r) for r in rows if r["source"] == "coros" or not aliases.get(str(r["run_id"]), set()) & live]
    return choices[:1] if args.get("latest") else choices


def save(db, user, external_id, segments, *, replace=False, clear=False, remove=None, use="owner_calculation"):
    if not isinstance(segments, list) or sum((bool(segments), clear, remove is not None)) != 1 or (replace and not segments):
        raise ValueError("Supply segments to add or replace, or clear them separately.")
    values = [normalize(s) for s in segments]
    with db._write_lock:
        key = str(select(db, user, {"run_id": external_id}, use)[0]["run_id"])
        ids = sessions.aliases(db, user).get(key, {key})
        conn = _conn(db)
        if replace or clear or remove is not None:
            sql = "DELETE FROM tr_run_supplements WHERE user_id=? AND external_id IN (" + ",".join("?" for _ in ids) + ")"
            if remove is not None:
                if not conn.execute("SELECT 1 FROM tr_run_supplements WHERE user_id=? AND id=? AND external_id IN ("
                                    + ",".join("?" for _ in ids) + ")", (user, remove, *ids)).fetchone():
                    raise ValueError("No such addition on this run.")
                conn.execute(sql + " AND id=?", (user, *ids, remove))
            else:
                conn.execute(sql, (user, *ids))
        conn.executemany("""INSERT INTO tr_run_supplements
            (user_id, external_id, placement, metres, seconds, reps, rest_seconds, label, notes)
            VALUES (?,?,?,?,?,?,?,?,?)""", [(user, key, *v) for v in values])
        db._commit()
    return key


def totals_by_external_id(db, user, ids):
    """Index additions once per requested alias group. Prefer the live COROS key."""
    wanted = set(map(str, ids))
    if not wanted:
        return {}
    rows = _conn(db).execute("SELECT * FROM tr_run_supplements WHERE user_id=? ORDER BY id", (user,)).fetchall()
    if not rows:
        return {}
    aliases = sessions.aliases(db, user)
    if aliases:
        for key, linked in db.connect().execute(
                "SELECT external_id,strava_external_id FROM trainer_imported_workouts WHERE user_id=? AND source='coros'",
                (user,)):
            if str(key) in wanted:
                wanted.discard(str(linked))
    out = {}
    for row in rows:
        key = row["external_id"]
        match = wanted & aliases.get(key, {key})
        if not match:
            continue
        total = out.setdefault(min(match), {"metres": 0., "seconds": 0., "elapsed": 0., "segments": []})
        n = row["reps"] or 1
        total["metres"] += n * row["metres"]
        total["seconds"] += n * row["seconds"]
        total["elapsed"] += n * row["seconds"] + (n - 1) * row["rest_seconds"]
        total["segments"].append({k: row[k] for k in row.keys() if k not in ("external_id", "user_id")})
    for total in out.values():
        total["segments"].sort(key=lambda s: PLACEMENTS.index(s["placement"]))
    return out


def totals_for_run(db, user, key):
    return totals_by_external_id(db, user, [key]).get(str(key), {})


def distinct_runs(db, user, rows):
    """A linked Strava row may still be visible during the COROS handover."""
    keys = {str(r["external_id"]) for r in rows if not r.get("strava_deleted_at")}
    if "strava_external_id" not in sessions._columns(db.connect()):
        return rows
    hidden = {str(link) for key, link in db.connect().execute(
        "SELECT external_id,strava_external_id FROM trainer_imported_workouts WHERE user_id=? "
        "AND source='coros' AND COALESCE(strava_external_id,'')!='' AND COALESCE(strava_deleted_at,'')=''",
        (user,)) if str(key) in keys}
    return [r for r in rows if r.get("strava_deleted_at") or str(r["external_id"]) not in hidden]


def combined(db, user, rows):
    """Decorate copies only. Callers supply source-filtered workouts."""
    rows = [dict(r) for r in rows]
    totals = totals_by_external_id(db, user, (r["external_id"] for r in rows if not r.get("strava_deleted_at")))
    if totals:
        rows = distinct_runs(db, user, rows)
    for r in rows:
        t = totals.get(str(r["external_id"]))
        if t and not r.get("strava_deleted_at"):
            r["added"] = t
            r["distance_meters"] = (r.get("distance_meters") or 0) + t["metres"]
            r["moving_time_seconds"] = (r.get("moving_time_seconds") or 0) + t["seconds"]
    return rows


def scoring(hist, efforts, total):
    """Separate bins preserve exact rep speeds. No synthetic timestamps, hills or bests."""
    before, after = [], []
    bins = dict(hist)
    for s in total.get("segments", []):
        if not s["reps"]:
            continue
        n, m, t = s["reps"], s["metres"], s["seconds"]
        bins[f"manual-{s['id']}"] = (n*t, n*m)
        target = before if s["placement"] == "prepend" else after
        for i in range(n):
            target.append(dict(manual=True, kind=f"Manual {m:g} m", metres=m, seconds=t,
                               avg_mps=m/t, top_mps=m/t, placement=s["placement"], segment_id=s["id"],
                               rest=s["rest_seconds"] if i < n-1 else 0))
    return bins, before + efforts + after
