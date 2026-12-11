"""Per-athlete pilot baseline and durable readiness facts.

The facts are deliberately derived on demand from one user's allowed activity
rows.  They are a readiness record, not a second copy of the activity log.
"""

import json
from datetime import date, datetime, timedelta, timezone

from . import analysis, source_policy, speed


MIN_USABLE = 5
SCHEMA = """CREATE TABLE IF NOT EXISTS tr_athlete_baselines (
    user_id INTEGER PRIMARY KEY,
    history_from TEXT NOT NULL DEFAULT '',
    history_to TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    usable_activity_count INTEGER NOT NULL DEFAULT 0,
    calculated_at TEXT NOT NULL,
    missing_reason TEXT NOT NULL DEFAULT '',
    zones_json TEXT NOT NULL DEFAULT '{}',
    speed_model_json TEXT NOT NULL DEFAULT '{}',
    normal_load REAL,
    plan_inputs_json TEXT NOT NULL DEFAULT '{}'
)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn(db):
    conn = db.connect()
    conn.execute(SCHEMA)
    return conn


def _activities(db, user_id):
    try:
        rows = _conn(db).execute(
            """SELECT source, started_at, workout_category, distance_meters, moving_time_seconds,
                      average_heartrate, max_heartrate, max_speed_mps, average_speed_mps
               FROM trainer_imported_workouts
               WHERE user_id = ? AND COALESCE(strava_deleted_at, '') = ''
               ORDER BY started_at""", (user_id,)
        ).fetchall()
    except Exception as exc:
        # Older/test databases may not have Strava's additive columns yet.
        if "no such column: strava_deleted_at" not in str(exc):
            raise
        rows = _conn(db).execute(
            """SELECT source, started_at, workout_category, distance_meters, moving_time_seconds,
                      average_heartrate, max_heartrate, max_speed_mps, average_speed_mps
               FROM trainer_imported_workouts WHERE user_id = ? ORDER BY started_at""", (user_id,)
        ).fetchall()
    return [dict(row) for row in rows if source_policy.allows(row["source"], "owner_calculation")]


def refresh(db, user_id, today=None):
    """Recalculate and persist readiness for exactly one athlete."""
    today = today or date.today()
    rows = _activities(db, user_id)
    usable = [row for row in rows if row.get("started_at") and row.get("moving_time_seconds")]
    sources = sorted({str(row["source"]).lower() for row in usable})
    days = sorted(str(row["started_at"])[:10] for row in usable)
    missing = "" if len(usable) >= MIN_USABLE else f"not enough history ({len(usable)} of {MIN_USABLE} usable activities)"

    zones = {}
    model = {}
    normal_load = None
    plan_inputs = {}
    if not missing:
        max_hr = analysis._max_hr(usable)
        zones = {"max_hr": round(max_hr), "bounds_bpm": [round(max_hr * p) for p in (.60, .70, .80, .90)]}
        run_rows = [row for row in usable if (row.get("workout_category") or "").startswith("run")]
        distances = [(row.get("distance_meters") or 0) for row in run_rows]
        weeks = {}
        loads = []
        for row in usable:
            try:
                day = date.fromisoformat(str(row["started_at"])[:10])
            except ValueError:
                continue
            monday = day - timedelta(days=day.weekday())
            weeks[monday] = weeks.get(monday, 0.0) + (row.get("distance_meters") or 0)
            if day >= today - timedelta(days=28):
                loads.append(analysis.load(row, max_hr))
        normal_load = round(sum(loads) / 4, 1)
        easy = speed.easy_speed(db, user_id, today)
        fitted = speed.model_at(speed._rows(db, user_id, today - timedelta(weeks=speed.FIT_WEEKS)), today)
        model = {key: fitted.get(key) for key in ("cs", "d_prime", "vmax", "how")}
        recent_weeks = [metres for monday, metres in weeks.items() if monday >= today - timedelta(weeks=4)]
        plan_inputs = {
            "easy_mps": easy,
            "average_weekly_run_miles": round(sum(recent_weeks) / max(1, len(recent_weeks)) / speed.METERS_PER_MILE, 1),
            "longest_run_miles": round(max(distances, default=0) / speed.METERS_PER_MILE, 1),
        }

    facts = {
        "user_id": user_id, "history_from": days[0] if days else "", "history_to": days[-1] if days else "",
        "sources": sources, "usable_activity_count": len(usable), "calculated_at": _now(),
        "missing_reason": missing, "zones": zones, "speed_model": model, "normal_load": normal_load,
        "plan_inputs": plan_inputs,
    }
    _conn(db).execute(
        """INSERT INTO tr_athlete_baselines
             (user_id,history_from,history_to,sources_json,usable_activity_count,calculated_at,missing_reason,
              zones_json,speed_model_json,normal_load,plan_inputs_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET
             history_from=excluded.history_from, history_to=excluded.history_to,
             sources_json=excluded.sources_json, usable_activity_count=excluded.usable_activity_count,
             calculated_at=excluded.calculated_at, missing_reason=excluded.missing_reason,
             zones_json=excluded.zones_json, speed_model_json=excluded.speed_model_json,
             normal_load=excluded.normal_load, plan_inputs_json=excluded.plan_inputs_json""",
        (user_id, facts["history_from"], facts["history_to"], json.dumps(sources), len(usable),
         facts["calculated_at"], missing, json.dumps(zones), json.dumps(model), normal_load, json.dumps(plan_inputs)),
    )
    db._commit()
    return facts


def get(db, user_id):
    row = _conn(db).execute("SELECT * FROM tr_athlete_baselines WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    for stored, public in (("sources_json", "sources"), ("zones_json", "zones"),
                           ("speed_model_json", "speed_model"), ("plan_inputs_json", "plan_inputs")):
        out[public] = json.loads(out.pop(stored) or ("[]" if public == "sources" else "{}"))
    return out
