"""Capstone run labels (docs/capstone_plan.md, step 3): Curtis says what each run was and how many strides or reps
he ran, without seeing what Dieter found.

The page is blind on purpose. It shows a run's date, title, miles, minutes and its raw speed over time (unmarked: the
same trace his watch shows), never Dieter's detected efforts, stride count, speed points or any score, so the labels
can test the detector (H1) fairly. He counts strides from memory, the title and that trace.

- tr_label_queue: runs waiting to be labelled (added by an assistant through the connector, or by him by date).
- tr_run_labels: every label he saves. Editing adds a new row (the newest is the label), so earlier answers are kept.
"""

import json
import time
from datetime import date, datetime, timedelta

from database import get_current_user_id

from . import runpage, speed

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tr_label_queue (
        user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL, reason TEXT DEFAULT '',
        added_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_id, workout_id))""",
    """CREATE TABLE IF NOT EXISTS tr_label_prompts (
        user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL, asked_at REAL,
        PRIMARY KEY (user_id, workout_id))""",
    """CREATE TABLE IF NOT EXISTS tr_run_labels (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL,
        session_type TEXT NOT NULL, reps INTEGER, rep_metres INTEGER, reps_unsure INTEGER DEFAULT 0,
        note TEXT DEFAULT '', labelled_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
)
SESSION_TYPES = {
    "easy": "Easy", "long": "Long run", "tempo": "Tempo", "threshold": "Threshold", "strides": "Strides",
    "hill_sprints": "Hill sprints", "short_reps": "Short reps", "track_reps": "Track reps", "race": "Race",
}
RUN_TYPES = ("run", "trailrun", "virtualrun")
# Ask him to label each new run until this many runs have a label (Studio #78). Change it here.
TARGET_LABELS = 50
# Only runs this recent count as "new": the backlog already in the queue is never nagged about.
PROMPT_WITHIN_DAYS = 3
MAX_REPS = 60


class Invalid(ValueError):
    pass


class LabelStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            for statement in SCHEMA:
                conn.execute(statement)
            conn.commit()
            self._ready = True
        return conn

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first.")
        return user

    def _commit(self):
        self.db._commit()

    def _series(self, w):
        if w["source"] != "strava" and w["source"] != "coros":
            return {}
        speed.ensure(self.db)
        row = self._conn().execute("SELECT series FROM tr_run_speed WHERE user_id = ? AND external_id = ?",
                                   (self._user(), w["external_id"])).fetchone()
        return speed.unpack(row["series"] or "") if row else {}

    @staticmethod
    def _laps(w):
        """His watch laps (or Strava's per-km splits when there is one lap or none) as plain rows: distance, time,
        pace. These are Strava's own figures, not Dieter's."""
        def load(text):
            try:
                rows = json.loads(text or "[]")
            except ValueError:
                return []
            return rows if isinstance(rows, list) else []
        rows, what = load(w["laps_json"]), "Laps"
        if len(rows) < 2:
            rows, what = load(w["splits_metric_json"]), "Splits (per km)"
        out = []
        for i, r in enumerate(rows[:60], 1):
            if not isinstance(r, dict):
                continue
            metres, seconds = float(r.get("distance") or 0), float(r.get("elapsed_time") or r.get("moving_time") or 0)
            if metres <= 0 or seconds <= 0:
                continue
            out.append({"n": i, "miles": round(metres / speed.METERS_PER_MILE, 2), "time": speed.clock(seconds),
                        "pace": speed.pace(metres / seconds)})
        return {"what": what, "rows": out} if len(out) > 1 else None

    def _run(self, w):
        """What the page may show about a run: no Dieter numbers."""
        day = (w["started_at"] or "")[:10]
        try:
            day_label = date.fromisoformat(day).strftime("%a %b %-d, %Y")
        except ValueError:
            day_label = day
        series = self._series(w)
        started = (w["started_at"] or "")[11:16]
        moving = w["moving_time_seconds"] or 0
        return {"workout_id": w["id"], "day": day, "day_label": day_label, "title": w["title"] or "Run",
                "start_time": started, "miles": round((w["distance_meters"] or 0) / speed.METERS_PER_MILE, 2),
                "minutes": round(moving / 60), "time": speed.clock(moving) if moving else "",
                "avg_pace": speed.pace((w["distance_meters"] or 0) / moving) if moving else "",
                "chart": runpage.speed_chart(series, [], None) if series else None,
                "map": runpage.route_map(series, []) if series else None, "laps": self._laps(w)}

    # -------------------------------------------------------- the queue

    def queue_runs(self, external_ids, reason=""):
        """Put runs (Strava or COROS ids) in the queue. Returns {added, already, missing}."""
        conn, user = self._conn(), self._user()
        added, already, missing = 0, 0, []
        for ext in [str(e).strip() for e in external_ids or [] if str(e).strip()]:
            row = conn.execute("SELECT id FROM trainer_imported_workouts WHERE external_id = ? AND user_id = ? "
                               "AND source IN ('strava', 'coros')", (ext, user)).fetchone()
            if not row:
                missing.append(ext)
                continue
            cur = conn.execute("INSERT OR IGNORE INTO tr_label_queue (user_id, workout_id, reason) VALUES (?, ?, ?)",
                               (user, row["id"], " ".join(str(reason or "").split())[:200]))
            added, already = added + cur.rowcount, already + (1 - cur.rowcount)
        self._commit()
        return {"added": added, "already": already, "missing": missing}

    def queue_day(self, day):
        """Put every run on a date in the queue (for him to add easy, tempo or threshold runs himself)."""
        try:
            day = date.fromisoformat(str(day).strip()).isoformat()
        except ValueError:
            raise Invalid("Pick a date.") from None
        conn, user = self._conn(), self._user()
        rows = conn.execute(
            f"""SELECT id FROM trainer_imported_workouts WHERE user_id = ? AND substr(started_at, 1, 10) = ?
                AND lower(activity_type) IN ({",".join("?" * len(RUN_TYPES))})""", (user, day, *RUN_TYPES)).fetchall()
        if not rows:
            raise Invalid(f"No runs on {day}.")
        for r in rows:
            conn.execute("INSERT OR IGNORE INTO tr_label_queue (user_id, workout_id, reason) VALUES (?, ?, 'added by date')",
                         (user, r["id"]))
        self._commit()
        return len(rows)

    def _queued(self):
        return self._conn().execute(
            """SELECT w.*, (SELECT l.id FROM tr_run_labels l WHERE l.workout_id = w.id AND l.user_id = q.user_id
                            ORDER BY l.id DESC LIMIT 1) AS label_id
               FROM tr_label_queue q JOIN trainer_imported_workouts w ON w.id = q.workout_id AND w.user_id = q.user_id
               WHERE q.user_id = ? ORDER BY w.started_at""", (self._user(),)).fetchall()

    @staticmethod
    def parse_ids(text):
        """"3,5,x" -> {3, 5}: the run ids a notification names."""
        return {int(p) for p in str(text or "").split(",") if p.strip().isdigit()}

    def page(self, only=None):
        """{waiting: unlabelled runs oldest first, done: labelled runs with their current label, counts}.
        With `only` (a set of run ids), just those runs; `older` then counts the other queued runs waiting."""
        waiting, done, older = [], [], 0
        for w in self._queued():
            if only is not None and w["id"] not in only:
                older += 0 if w["label_id"] else 1
                continue
            run = self._run(w)
            if w["label_id"]:
                run["label"] = self.current(w["id"])
                done.append(run)
            else:
                waiting.append(run)
        return {"waiting": waiting, "done": done, "total": len(waiting) + len(done), "older": older}

    # -------------------------------------------------------- labels

    def current(self, workout_id):
        row = self._conn().execute("SELECT * FROM tr_run_labels WHERE workout_id = ? AND user_id = ? ORDER BY id DESC "
                                   "LIMIT 1", (workout_id, self._user())).fetchone()
        if not row:
            return None
        return {"session_type": row["session_type"], "type_label": SESSION_TYPES.get(row["session_type"], ""),
                "reps": row["reps"], "rep_metres": row["rep_metres"], "reps_unsure": bool(row["reps_unsure"]),
                "note": row["note"] or "", "labelled_at": row["labelled_at"]}

    def save(self, workout_id, session_type, reps="", rep_metres="", reps_unsure=False, note=""):
        conn, user = self._conn(), self._user()
        if not conn.execute("SELECT 1 FROM tr_label_queue WHERE workout_id = ? AND user_id = ?",
                            (workout_id, user)).fetchone():
            raise Invalid("That run isn't in your labelling queue.")
        if session_type not in SESSION_TYPES:
            raise Invalid("Pick what kind of run it was.")

        def number(value, what, top):
            value = str(value or "").strip()
            if not value:
                return None
            if not value.isdigit() or not 0 <= int(value) <= top:
                raise Invalid(f"{what} is a whole number from 0 to {top}.")
            return int(value)

        count = number(reps, "Strides or reps", MAX_REPS)
        metres = number(rep_metres, "Rep distance", 5000)
        if count is None and not reps_unsure:
            raise Invalid("Say how many strides or reps (0 if none), or tick 'Not sure'.")
        conn.execute("INSERT INTO tr_run_labels (user_id, workout_id, session_type, reps, rep_metres, reps_unsure, note) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (user, workout_id, session_type, count, metres,
                                                      1 if reps_unsure else 0, " ".join(str(note or "").split())[:300]))
        self._commit()

    # -------------------------------------------------------- asking for labels after new runs

    def labelled_count(self):
        """How many different runs have a label."""
        return self._conn().execute("SELECT COUNT(DISTINCT workout_id) FROM tr_run_labels WHERE user_id = ?",
                                    (self._user(),)).fetchone()[0]

    def prompt_new(self, notify, now=None):
        """One For you item (with a push) asking him to label the run(s) that arrived since the last ask, while
        they're fresh. Skips queued runs (the backlog), runs already asked about and anything older than
        PROMPT_WITHIN_DAYS; stops at TARGET_LABELS labelled runs. Returns the workout ids asked about."""
        conn, user = self._conn(), self._user()
        now = now or time.time()
        if notify is None or self.labelled_count() >= TARGET_LABELS:
            return []
        since = (datetime.fromtimestamp(now) - timedelta(days=PROMPT_WITHIN_DAYS)).strftime("%Y-%m-%d")
        rows = conn.execute(
            f"""SELECT w.id, w.title FROM trainer_imported_workouts w
                WHERE w.user_id = ? AND w.source IN ('strava', 'coros') AND substr(w.started_at, 1, 10) >= ?
                  AND lower(w.activity_type) IN ({",".join("?" * len(RUN_TYPES))})
                  AND NOT EXISTS (SELECT 1 FROM tr_label_queue q WHERE q.user_id = w.user_id AND q.workout_id = w.id)
                  AND NOT EXISTS (SELECT 1 FROM tr_label_prompts p WHERE p.user_id = w.user_id AND p.workout_id = w.id)
                  AND NOT EXISTS (SELECT 1 FROM tr_run_labels l WHERE l.user_id = w.user_id AND l.workout_id = w.id)
                ORDER BY w.started_at DESC""", (user, since, *RUN_TYPES)).fetchall()
        if not rows:
            return []
        for r in rows:
            conn.execute("INSERT OR IGNORE INTO tr_label_queue (user_id, workout_id, reason) VALUES (?, ?, 'new run')",
                         (user, r["id"]))
            conn.execute("INSERT OR IGNORE INTO tr_label_prompts (user_id, workout_id, asked_at) VALUES (?, ?, ?)",
                         (user, r["id"], now))
        self._commit()
        first = rows[0]
        many = len(rows) > 1
        title = f"Label your {len(rows)} new runs" if many else "Label your new run"
        key = f"labels:{first['id']}"
        ids = ",".join(str(r["id"]) for r in sorted(rows, key=lambda r: r["id"]))
        notify.post(user, "trainer", key, title, url=f"/apps/trainer/labels?runs={ids}#run-{first['id']}", kind="labels",
                    push=True, body="Tap to say what each was and how many strides" if many
                    else "Tap to say what it was and how many strides", minutes=1)
        notify.done_kind(user, "labels", keep_key=key)
        return [r["id"] for r in rows]
