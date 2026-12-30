"""Allowlisted facts for Social Studio. Never read workout payloads or report bodies."""

import math
import re
from datetime import date, datetime, timedelta, timezone

from .clock import today, local_zone
from .generation import Candidate, eligible_text


OWNED_RUNNING_SOURCES = ("coros", "zepp")


class WeeklyCandidates:
    def __init__(self, db, today_fn=today):
        self.db = db
        self.today = today_fn

    def __call__(self, user_id, week):
        start = date.fromisoformat(week)
        end = self.today()
        return [*self._running(user_id, end - timedelta(days=7), end),
                *self._milestones(user_id, start, start + timedelta(days=7))]

    def _running(self, user_id, start, end):
        # COROS stores a local date, Zepp an instant. Widen the SQL prefilter
        # for offsets, then enforce the exact local half-open interval.
        rows = self.db.connect().execute(
            """SELECT external_id, source, started_at, distance_meters, moving_time_seconds
               FROM trainer_imported_workouts
               WHERE user_id=? AND lower(source) IN (?,?)
                 AND lower(activity_type) IN ('run', 'trailrun', 'trail run', 'virtualrun', 'virtual run')
                 AND started_at >= ? AND started_at < ?
               ORDER BY started_at DESC, id DESC""",
            (user_id, *OWNED_RUNNING_SOURCES, (start - timedelta(days=1)).isoformat(),
             (end + timedelta(days=1)).isoformat()))
        candidates = []
        seen = set()
        for row in rows:
            try:
                day = today(datetime.fromisoformat(row["started_at"].replace("Z", "+00:00")))
                miles = float(row["distance_meters"]) / 1609.344
                seconds = float(row["moving_time_seconds"])
            except (TypeError, ValueError, OverflowError):
                continue
            if not start <= day < end or not all(math.isfinite(v) and v > 0 for v in (miles, seconds)):
                continue
            key = (day, round(miles, 2), round(seconds / 60))
            if key in seen:
                continue
            seen.add(key)
            source = row["source"].lower()
            run_id = row["external_id"] or ""
            url = (f"/apps/trainer/run/{run_id}" if source == "coros" and run_id.isalnum()
                   else f"/apps/trainer/log?year={day.year}")
            distance = f"{miles:.2f}".rstrip("0").rstrip(".")
            if distance == "0":
                continue
            unit = "mile" if distance == "1" else "miles"
            text = f"Ran {distance} {unit} on {day:%b} {day.day}, {day.year}."
            label = f"{source.upper()} · {start:%b %d, %Y} – {end - timedelta(days=1):%b %d, %Y}"
            candidates.append(Candidate("running", text, source, url, label))
        return candidates

    def _milestones(self, user_id, start, end):
        # Report timestamps are UTC. A completed request is evidence of the
        # change, never evidence that it improved a metric or proved a result.
        def utc(day):
            return datetime.combine(day, datetime.min.time(), local_zone()).astimezone(timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%S")

        conn = self.db.connect()
        deleted = conn.execute("SELECT 1 FROM sqlite_master WHERE name='studio_deleted_reports'").fetchone()
        exclusion = "AND id NOT IN (SELECT report_id FROM studio_deleted_reports)" if deleted else ""
        rows = conn.execute(
            f"""SELECT id, title FROM app_feedback_reports
                WHERE user_id=? AND status='done' AND updated_at >= ? AND updated_at < ?
                {exclusion} ORDER BY updated_at DESC, id DESC LIMIT 40""",
            (user_id, utc(start), utc(end)))
        for row in rows:
            title = re.sub(r"^\[[^]]+\]\s*", "", row["title"]).strip()
            if not eligible_text(title) or re.search(
                    r"\b(fix(?:es|ed)?|refactor|bump|patch|lint|cleanup|typo|debug|deploy|retry|rerun|"
                    r"workflow|migration|dependency|dependencies|timeout|rollback|ci|worker|tests?)\b", title, re.I):
                continue
            yield Candidate("milestone", title, "studio", f"/apps/issues/{row['id']}", "Completed change")
