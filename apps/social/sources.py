"""Allowlisted, Dieter-owned facts for Social Studio's weekly drafts."""

from datetime import date, timedelta

from .clock import today
from .generation import Candidate


OWNED_RUNNING_SOURCES = ("coros", "zepp")


class WeeklyCandidates:
    """Read safe summaries only; never expose raw provider payloads or private notes."""

    def __init__(self, db, today_fn=today):
        self.db = db
        self.today = today_fn

    def __call__(self, user_id, week):
        start = date.fromisoformat(week)
        end = start + timedelta(days=7)
        local_today = self.today()
        return [*self._running(user_id, local_today - timedelta(days=7), local_today),
                *self._milestones(user_id, start, end)]

    def _running(self, user_id, start, end):
        placeholders = ",".join("?" for _ in OWNED_RUNNING_SOURCES)
        rows = self.db.connect().execute(
            f"""SELECT external_id, source, started_at, distance_meters, moving_time_seconds
                FROM trainer_imported_workouts
                WHERE user_id=? AND lower(source) IN ({placeholders})
                  AND lower(activity_type) IN ('run', 'trailrun', 'trail run', 'virtualrun', 'virtual run')
                  AND substr(started_at, 1, 10) >= ? AND substr(started_at, 1, 10) < ?
                ORDER BY started_at DESC, id DESC LIMIT 3""",
            (user_id, *OWNED_RUNNING_SOURCES, start.isoformat(), end.isoformat()),
        ).fetchall()
        candidates = []
        for row in rows:
            if row["distance_meters"] is None or row["moving_time_seconds"] is None:
                continue
            kilometres = float(row["distance_meters"]) / 1000
            minutes = max(1, round(float(row["moving_time_seconds"]) / 60))
            run_day = date.fromisoformat(row["started_at"][:10])
            day = f"{run_day.strftime('%b')} {run_day.day}"
            candidates.append(Candidate(
                "running", f"Ran {kilometres:.2f} km in {minutes} minutes on {day}.", row["source"].lower(),
                f"/apps/trainer/run/{row['external_id']}", f"{row['source'].upper()} training log"))
        return candidates

    def _milestones(self, user_id, start, end):
        rows = self.db.connect().execute(
            """SELECT id, title FROM app_feedback_reports
               WHERE user_id=? AND status='done' AND updated_at >= ? AND updated_at < ?
               ORDER BY updated_at DESC, id DESC LIMIT 3""",
            (user_id, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [Candidate("milestone", f"Completed Dieter milestone: {row['title']}", "studio",
                          f"/studio/{row['id']}", f"Studio #{row['id']}") for row in rows]
