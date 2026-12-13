"""A race's three times (Studio #185): measured, converted and official.

- Measured: what the watch read (5.08 km in 18:17).
- Converted: that time at the race distance, by plain pace (5K equivalent 17:58). Shown only when the watch read
  more than 0.5% off a standard distance and the course isn't marked certified; labelled converted, never official.
- Official: the result he gives (in a run note, a check-in answer, or set from the run page or a connector tool).
  A saved one wins; otherwise one he wrote in a note ("official 18:17", "I had 18:17") is used.

"Certified course" is per race: unknown until he says. Certified means the race distance is trusted, so the
watch's extra distance is GPS and running wide, and no converted time is shown.

A race is a run that is labelled one, a session his notes call a race, or a run he saved a result for. In a race
session (warm-up, race, cool-down) the race is the fastest run within 5% of a standard distance.
"""

import re
import time

from . import sessions

DISTANCES = (("mile", 1609.344), ("3K", 3000.0), ("5K", 5000.0), ("8K", 8000.0), ("10K", 10000.0),
             ("15K", 15000.0), ("half", 21097.5), ("marathon", 42195.0))
NAMES = {"mile": "Mile", "half": "Half marathon", "marathon": "Marathon"}
SNAP = 0.05        # the watch reads within 5% of a standard distance
SHOW_OVER = 0.005  # converted time shown only when the watch is more than 0.5% off

SCHEMA = """CREATE TABLE IF NOT EXISTS tr_race_results (
    user_id INTEGER NOT NULL,
    external_id TEXT NOT NULL,
    official_seconds REAL,
    certified INTEGER,
    updated_at REAL,
    PRIMARY KEY (user_id, external_id)
)"""

_TIME = r"(\d{1,2}:\d{2}(?::\d{2})?)"
OFFICIAL = re.compile(r"\b(?:official(?:\s+time)?|chip(?:\s+time)?|gun(?:\s+time)?|finish(?:ed|ing)?(?:\s+time)?"
                      r"|i\s+(?:had|ran|got|did)|time\s+was|result(?:\s+was)?)\b\D{0,15}?" + _TIME, re.I)
RACED = re.compile(r"\b(?:rac(?:e|ed|ing)|parkrun)\b", re.I)

_NOT_GIVEN = object()


def _conn(db):
    conn = db.connect()
    if not getattr(db, "_race_results_ready", False):
        conn.execute(SCHEMA)
        db._commit()
        db._race_results_ready = True
    return conn


def parse_time(text):
    """Seconds for "18:17" or "1:23:45"; None for anything else."""
    text = str(text or "").strip()
    if not re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", text):
        return None
    parts = [int(p) for p in text.split(":")]
    if any(p >= 60 for p in parts[1:]):
        return None
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds or None


def clock(seconds):
    """18:17, or 1:23:45 from an hour (rounded to the second; pass int() first to cut instead)."""
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def snap(distance_m):
    """(name, metres) of the standard distance the watch reading is within 5% of, or None."""
    if not distance_m:
        return None
    name, metres = min(DISTANCES, key=lambda d: abs(distance_m - d[1]) / d[1])
    return (name, metres) if abs(distance_m - metres) / metres <= SNAP else None


def converted_seconds(seconds, watch_m, race_m):
    """The watch time at the race distance, at the same pace."""
    return seconds * race_m / watch_m


def official_from_text(text, near_seconds=None):
    """An official time he wrote ("official 18:17", "I had 18:17"). With near_seconds, only a time within a quarter
    of it counts, so a pace or a split isn't read as the result."""
    for match in OFFICIAL.finditer(str(text or "")):
        seconds = parse_time(match.group(1))
        if seconds and (not near_seconds or abs(seconds - near_seconds) <= near_seconds * 0.25):
            return seconds
    return None


def saved(db, user_id, ids):
    """His saved result for any of these ids (linked copies are one run): {official_seconds, certified} or None."""
    ids = [str(i) for i in ids if i]
    if not ids:
        return None
    row = _conn(db).execute(
        f"SELECT * FROM tr_race_results WHERE user_id = ? AND external_id IN ({','.join('?' * len(ids))}) "
        "ORDER BY updated_at DESC LIMIT 1", (user_id, *ids)).fetchone()
    return dict(row) if row else None


def save(db, user_id, external_id, official_seconds=_NOT_GIVEN, certified=_NOT_GIVEN):
    """Set the official time (None clears it) and/or certified (True, False or None for unknown) for one race.
    What isn't given stays as it was."""
    conn = _conn(db)
    ids = sessions.aliases(db, user_id).get(str(external_id), set()) | {str(external_id)}
    current = saved(db, user_id, ids) or {}
    official = current.get("official_seconds") if official_seconds is _NOT_GIVEN else official_seconds
    cert = current.get("certified") if certified is _NOT_GIVEN else (None if certified is None else int(bool(certified)))
    conn.execute(f"DELETE FROM tr_race_results WHERE user_id = ? AND external_id IN ({','.join('?' * len(ids))})",
                 (user_id, *ids))
    conn.execute("INSERT INTO tr_race_results (user_id, external_id, official_seconds, certified, updated_at) "
                 "VALUES (?, ?, ?, ?, ?)", (user_id, str(external_id), official, cert, time.time()))
    db._commit()


def _texts(db, user_id, session):
    """His own words about this session: check-in answers covering its runs and his run notes."""
    conn = db.connect()
    ids = set().union(*(sessions.ids(run) for run in session)) if session else set()
    texts = []
    try:
        for row in conn.execute("SELECT run_ids, answer FROM tr_recovery_checkins WHERE user_id = ? "
                                "AND COALESCE(answer, '') != ''", (user_id,)):
            if any(f'"{i}"' in (row["run_ids"] or "") for i in ids):
                texts.append(row["answer"])
    except Exception:
        pass  # the check-in table is made on first use
    workouts = [run["id"] for run in session if run.get("id")]
    if workouts:
        try:
            texts.extend(row["notes"] for row in conn.execute(
                f"SELECT notes FROM trainer_run_reflections WHERE user_id = ? AND imported_workout_id IN "
                f"({','.join('?' * len(workouts))}) AND COALESCE(notes, '') != ''", (user_id, *workouts)))
        except Exception:
            pass
    return texts


def _seconds(db, user_id, run):
    """The watch's time for a run: moving time, or elapsed when there is none."""
    row = db.connect().execute("SELECT moving_time_seconds, elapsed_time_seconds FROM trainer_imported_workouts "
                               "WHERE id = ?", (run["id"],)).fetchone()
    if row and (row["moving_time_seconds"] or row["elapsed_time_seconds"]):
        return row["moving_time_seconds"] or row["elapsed_time_seconds"]
    return run.get("elapsed_s") or 0


def for_session(db, user_id, session):
    """The race in a session (raw runs from sessions.live_runs), with its three times, or None when it isn't one:
    {id, ids, race, race_m, watch_km, watch_time, extra_m, converted, official, official_from, certified}."""
    if not session:
        return None
    ids = set().union(*(sessions.ids(run) for run in session))
    result = saved(db, user_id, ids)
    texts = _texts(db, user_id, session)
    if not (result or sessions.is_race(session) or any(RACED.search(t or "") for t in texts)):
        return None
    candidates = []
    for run in session:
        seconds = _seconds(db, user_id, run)
        hit = snap(run["distance_m"])
        if seconds and hit:
            candidates.append((run["distance_m"] / seconds, run, seconds, hit))
    if result:
        chosen = [c for c in candidates if result["external_id"] in sessions.ids(c[1])] or candidates
    else:
        chosen = candidates
    if not chosen:
        return None
    _, run, seconds, (name, race_m) = max(chosen, key=lambda c: c[0])
    watch_m = run["distance_m"]
    certified = None if not result or result.get("certified") is None else bool(result["certified"])
    official, official_from = (result or {}).get("official_seconds"), "saved" if result and \
        result.get("official_seconds") else ""
    if not official:
        for text in texts:
            official = official_from_text(text, near_seconds=seconds)
            if official:
                official_from = "note"
                break
    off = abs(watch_m - race_m) / race_m
    converted = None
    if off > SHOW_OVER and not certified:
        converted = clock(int(converted_seconds(seconds, watch_m, race_m)))  # whole seconds, cut not rounded
    return {"id": run["external_id"], "ids": sorted(sessions.ids(run)), "race": NAMES.get(name, name),
            "race_m": race_m, "watch_km": f"{watch_m / 1000:.2f}", "watch_time": clock(seconds),
            "extra_m": round(watch_m - race_m), "converted": converted,
            "official": clock(official) if official else None, "official_from": official_from or None,
            "certified": certified}


def for_run(db, user_id, day, external_id):
    """The race summary of the session this run belongs to, or None."""
    return for_session(db, user_id, sessions.session_of(db, user_id, day, external_id))


def text(summary):
    """One line for a list: "5K equivalent 17:58 (converted) · watch 5.08 km in 18:17"."""
    if not summary:
        return ""
    parts = []
    if summary["official"]:
        parts.append(f"{summary['race']} official {summary['official']}")
    if summary["converted"]:
        parts.append(f"{summary['race']} equivalent {summary['converted']} (converted)")
    parts.append(f"watch {summary['watch_km']} km in {summary['watch_time']}")
    return " · ".join(parts)
