"""Production health canaries owned by Trainer."""

from datetime import datetime, timedelta
import time

from core.health import ProbeResult
from .strava import Sync


CANARY_USER_ID = -126
CANARY_PREFIX = "health:strava-run-intake:"
STALE_AFTER = timedelta(hours=2)


def _result(ok, summary):
    return ProbeResult(ok, summary)


def _cleanup(sync, marker=None, now=None):
    """Remove only this canary's exact rows, plus expired rows bearing its prefix."""
    conn = sync._conn()
    cutoff = (now or datetime.utcnow()) - STALE_AFTER
    if marker:
        conn.execute("DELETE FROM tr_strava_events WHERE object_id = ? AND owner_id = ?", (marker, marker))
        conn.execute("DELETE FROM trainer_imported_workouts WHERE user_id = ? AND source = 'strava' "
                     "AND external_id = ? AND title = ?", (CANARY_USER_ID, marker, marker))
        conn.execute("DELETE FROM trainer_profiles WHERE user_id = ? AND strava_athlete_id = ?",
                     (CANARY_USER_ID, marker))
    conn.execute("DELETE FROM tr_strava_events WHERE object_id LIKE ? AND owner_id = object_id "
                 "AND received_at < ?", (f"{CANARY_PREFIX}%", cutoff.strftime("%Y-%m-%d %H:%M:%S")))
    conn.execute("DELETE FROM trainer_imported_workouts WHERE user_id = ? AND source = 'strava' "
                 "AND external_id LIKE ? AND title = external_id AND created_at < ?",
                 (CANARY_USER_ID, f"{CANARY_PREFIX}%", cutoff.strftime("%Y-%m-%d %H:%M:%S")))
    conn.execute("DELETE FROM trainer_profiles WHERE user_id = ? AND strava_athlete_id LIKE ? "
                 "AND updated_at < ?", (CANARY_USER_ID, f"{CANARY_PREFIX}%", cutoff.strftime("%Y-%m-%d %H:%M:%S")))
    sync.db._commit()


def strava_run_intake(db, marker=None, now=None):
    """Run a marked create event through receive/process without Strava or real-user data."""
    marker = marker or f"{CANARY_PREFIX}{int(time.time())}"
    if not marker.startswith(CANARY_PREFIX):
        return _result(False, "Synthetic Strava marker was rejected")
    if db.get_user_by_id(CANARY_USER_ID):
        return _result(False, "Synthetic health user collides with a real account")

    activity = {
        "id": marker, "name": marker, "type": "Run", "sport_type": "Run",
        "start_date": "2026-01-01T00:00:00Z", "start_date_local": "2026-01-01T00:00:00",
        "distance": 1000, "moving_time": 300, "elapsed_time": 300,
    }
    sync = Sync(db, call=lambda *args, **kwargs: activity, speed_analyzer=lambda *args: None)
    conn = sync._conn()
    _cleanup(sync, now=now)
    try:
        conn.execute("INSERT INTO trainer_profiles (user_id, strava_athlete_id, strava_access_token, "
                     "strava_refresh_token, strava_token_expires_at) VALUES (?, ?, 'health', 'health', ?)",
                     (CANARY_USER_ID, marker, int(time.time()) + 600))
        db._commit()
        event = {"object_type": "activity", "object_id": marker, "aspect_type": "create",
                 "owner_id": marker, "updates": {"health": True}}
        subscription = sync.get("subscription_id")
        if subscription:
            event["subscription_id"] = subscription
        if not sync.receive(event) or sync.process(limit=1) != 1:
            return _result(False, "Synthetic Strava create event was not processed")
        row = conn.execute("SELECT 1 FROM trainer_imported_workouts WHERE user_id = ? AND source = 'strava' "
                           "AND external_id = ? AND title = ? AND workout_category LIKE 'run%'",
                           (CANARY_USER_ID, marker, marker)).fetchone()
        return _result(bool(row), "Synthetic Strava create event produced a run" if row
                       else "Synthetic Strava create event produced no run")
    finally:
        _cleanup(sync, marker, now)
