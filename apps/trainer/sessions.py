"""Run sessions (Studio #184): a warm-up, a race and a cool-down are one outing, not three.

Runs on the same local day count as one session when each starts less than GAP_MINUTES after the previous one
ended. Linked copies (a COROS run and the Strava copy it replaced, joined by strava_external_id) are one run: any
of their ids names the same run. Read-only; nothing here writes.
"""

from datetime import datetime, timedelta

GAP_MINUTES = 60


def _parse(value):
    try:
        return datetime.fromisoformat(str(value or "")[:19])
    except ValueError:
        return None


def _columns(conn):
    return {row[1] for row in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}


def live_runs(db, user_id, day):
    """His runs on one local day that are in the log (replaced or deleted copies left out), oldest first:
    [{id, source, external_id, strava_external_id, start, end, title, category, distance_m, elapsed_s}]."""
    conn = db.connect()
    columns = _columns(conn)
    if not columns:
        return []
    local = "COALESCE(NULLIF(started_at_local, ''), started_at)" if "started_at_local" in columns else "started_at"
    linked = "COALESCE(strava_external_id, '')" if "strava_external_id" in columns else "''"
    gone = "AND COALESCE(strava_deleted_at, '') = ''" if "strava_deleted_at" in columns else ""
    rows = conn.execute(
        f"SELECT id, source, external_id, {linked} AS strava_external_id, {local} AS start_local, title, "
        "workout_category, activity_type, distance_meters, elapsed_time_seconds, moving_time_seconds "
        f"FROM trainer_imported_workouts WHERE user_id = ? AND substr({local}, 1, 10) = ? {gone} "
        "AND lower(COALESCE(workout_category, activity_type, '')) LIKE '%run%' ORDER BY start_local, id",
        (user_id, str(day)[:10])).fetchall()
    out = []
    for r in rows:
        start = _parse(r["start_local"])
        seconds = r["elapsed_time_seconds"] or r["moving_time_seconds"] or 0
        out.append({"id": r["id"], "source": r["source"], "external_id": str(r["external_id"]),
                    "strava_external_id": str(r["strava_external_id"] or ""), "start": start,
                    "end": start + timedelta(seconds=seconds) if start else None, "title": r["title"] or "Run",
                    "category": (r["workout_category"] or "").lower(), "distance_m": r["distance_meters"] or 0,
                    "elapsed_s": seconds})
    return out


def group(runs, gap_minutes=GAP_MINUTES):
    """Runs (oldest first, each with start and end) split into sessions: lists of runs."""
    sessions = []
    for run in runs:
        last = sessions[-1][-1] if sessions else None
        if (last is not None and run["start"] and last["end"] and
                run["start"] - last["end"] < timedelta(minutes=gap_minutes)):
            sessions[-1].append(run)
        else:
            sessions.append([run])
    return sessions


def ids(run):
    """Every id that names this run: its own, and its linked Strava copy's."""
    return {i for i in (run["external_id"], run["strava_external_id"]) if i}


def aliases(db, user_id):
    """{external id: every id of the same run}, for linked COROS and Strava copies."""
    conn = db.connect()
    if "strava_external_id" not in _columns(conn):
        return {}
    out = {}
    for row in conn.execute("SELECT external_id, strava_external_id FROM trainer_imported_workouts WHERE user_id = ? "
                            "AND source = 'coros' AND COALESCE(strava_external_id, '') != ''", (user_id,)):
        both = {str(row["external_id"]), str(row["strava_external_id"])}
        for one in both:
            out.setdefault(one, set()).update(both)
    return out


def session_of(db, user_id, day, external_id):
    """The session on that day holding the run with this id (either copy's), or None."""
    wanted = {str(external_id)} | aliases(db, user_id).get(str(external_id), set())
    for session in group(live_runs(db, user_id, day)):
        if any(ids(run) & wanted for run in session):
            return session
    return None


def is_race(session, kinds=()):
    """A race: one of its runs is labelled a race, or what was fast in it was a race distance."""
    return any("race" in run["category"] or "race" in run["title"].lower() for run in session) or \
        any(kind in ("3K", "5K", "10K", "half", "marathon") for kind in kinds)


def view(session, db=None, user_id=None):
    """A session ready for the log and run-page templates, without changing its runs."""
    if not session:
        return None
    if db is not None:
        from . import run_supplements
        totals = run_supplements.totals_by_external_id(db, user_id, [r["external_id"] for r in session])
        if totals:
            session = run_supplements.distinct_runs(db, user_id, session)
        session = [dict(r, distance_m=r["distance_m"] + totals.get(r["external_id"], {}).get("metres", 0),
                        elapsed_s=r["elapsed_s"] + totals.get(r["external_id"], {}).get("elapsed", 0))
                   for r in session]
    miles = sum(run["distance_m"] for run in session) / 1609.344
    seconds = sum(run["elapsed_s"] for run in session)
    first = session[0]
    runs = [dict(run, page_url=(f"/apps/trainer/run/{run['external_id']}"
                                if run["source"] in ("strava", "coros")
                                and run["external_id"].isalnum() else None))
            for run in session]
    return {"day": first["start"].date() if first["start"] else None,
            "time": first["start"].strftime("%H:%M") if first["start"] else "",
            "title": "Run session" if len(session) > 1 else first["title"],
            "miles": round(miles, 2), "minutes": round(seconds / 60), "runs": runs}


def recent(db, user_id, limit=12):
    """Recent run sessions, newest first. Replaced copies are left out by live_runs."""
    conn = db.connect()
    columns = _columns(conn)
    if not columns:
        return []
    local = "COALESCE(NULLIF(started_at_local, ''), started_at)" if "started_at_local" in columns else "started_at"
    gone = "AND COALESCE(strava_deleted_at, '') = ''" if "strava_deleted_at" in columns else ""
    days = conn.execute(
        f"SELECT DISTINCT substr({local}, 1, 10) AS day FROM trainer_imported_workouts "
        f"WHERE user_id = ? {gone} AND lower(COALESCE(workout_category, activity_type, '')) LIKE '%run%' "
        "ORDER BY day DESC LIMIT ?", (user_id, int(limit))).fetchall()
    result = []
    for row in days:
        result.extend(view(one, db, user_id) for one in group(live_runs(db, user_id, row["day"])))
    result.sort(key=lambda item: (item["day"], item["time"]), reverse=True)
    return result[:limit]
