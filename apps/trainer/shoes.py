"""Per-athlete shoe defaults, actual mileage and after-run feedback.

The usage rows remain the mileage ledger. Only whole-run assignments made here
follow distance revisions. Legacy rows and explicit splits keep their distances.
"""

from datetime import date, datetime, timedelta
from math import isfinite

from database import get_current_user_id

from . import activity_history, clock, injuries, speed, strava

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tr_shoe_defaults (
        user_id INTEGER NOT NULL, effective_at TEXT NOT NULL, shoe_id INTEGER,
        PRIMARY KEY (user_id, effective_at))""",
    """CREATE TABLE IF NOT EXISTS tr_run_shoe_choices (
        user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL, choice TEXT NOT NULL,
        copy_of INTEGER, PRIMARY KEY (user_id, workout_id))""",
    """CREATE TABLE IF NOT EXISTS tr_run_checkin_skips (
        user_id INTEGER NOT NULL, workout_id INTEGER NOT NULL, skipped_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, workout_id))""",
)
RUN_TYPES = tuple(sorted(activity_history.RUN_TYPES))
ASK_DAYS = 10            # runs from the last 10 days get the check-in; older ones are left alone
REPLACE_MILES = 400      # "time for a new pair?" from here
FEELS = {1: "very easy", 3: "easy", 5: "steady", 7: "hard", 9: "very hard", 10: "all out"}


class Invalid(ValueError):
    pass


def _miles(metres):
    return round((metres or 0) / speed.METERS_PER_MILE, 1)


def local_timestamp(value):
    try:
        start = datetime.fromisoformat(str(value))
        if start.tzinfo:
            start = clock.local_at(start.timestamp())
        return start.isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return ""


def _start(row):
    return local_timestamp(row["started_at_local"] or row["started_at"])


def _default(conn, user, at):
    return conn.execute(
        "SELECT shoe_id, effective_at FROM tr_shoe_defaults WHERE user_id=? AND effective_at<=? "
        "ORDER BY effective_at DESC LIMIT 1", (user, at)).fetchone()


def _provider_copy(conn, user, row, start):
    """COROS/Strava already use takeover. Also recognize a watch recording imported via Zepp.
    Never equate two manual runs, or infer a match from a calendar date alone."""
    if row["source"] not in ("strava", "coros", "zepp") or not row["distance_meters"]:
        return None
    if len(row["started_at_local"] or row["started_at"] or "") <= 10:
        return None
    candidates = conn.execute(
        """SELECT w.*, c.copy_of FROM trainer_imported_workouts w
           LEFT JOIN tr_run_shoe_choices c ON c.user_id=w.user_id AND c.workout_id=w.id
           WHERE w.user_id=? AND w.source IN ('zepp','coros','strava') AND w.source<>?
             AND (w.source='zepp' OR ?='zepp') AND COALESCE(w.strava_deleted_at,'')=''
             AND substr(w.started_at,1,10) BETWEEN date(?, '-1 day') AND date(?, '+1 day')
             AND abs(w.distance_meters - ?) <= max(250, ? * 0.05)""",
        (user, row["source"], row["source"], start, start, row["distance_meters"], row["distance_meters"]))
    matches = {w["copy_of"] or w["id"] for w in candidates
               if (w["activity_type"] or "").lower() in RUN_TYPES and _start(w) == start}
    return matches.pop() if len(matches) == 1 else None


def assign_import(db, user, source, external_id):
    """After the importer finalizes local time, visibility and any takeover, before its commit.
    A background sync's athlete can differ from the signed-in user."""
    with db._write_lock:
        conn = ShoeStore(db)._conn()
        w = conn.execute("SELECT * FROM trainer_imported_workouts WHERE user_id=? AND source=? AND external_id=?",
                         (user, source, str(external_id))).fetchone()
        if not w or w["strava_deleted_at"] or (w["activity_type"] or "").lower() not in RUN_TYPES:
            return
        key = (user, w["id"])
        choice = conn.execute("SELECT choice FROM tr_run_shoe_choices WHERE user_id=? AND workout_id=?", key).fetchone()
        if choice:
            if choice["choice"] in ("default", "whole") and w["distance_meters"] is not None:
                conn.execute("UPDATE trainer_workout_shoes SET distance_meters=? "
                             "WHERE user_id=? AND imported_workout_id=?", (w["distance_meters"], *key))
            return
        if conn.execute("SELECT 1 FROM trainer_workout_shoes WHERE user_id=? AND imported_workout_id=?", key).fetchone():
            return
        start = _start(w)
        default = _default(conn, user, start)
        if not default or not default["shoe_id"]:
            return
        original = _provider_copy(conn, user, w, start)
        if original:
            conn.execute("INSERT INTO tr_run_shoe_choices VALUES (?, ?, 'copy', ?)", (*key, original))
            return
        added = conn.execute(
            "INSERT INTO trainer_workout_shoes (user_id, imported_workout_id, shoe_id, distance_meters) "
            "SELECT ?, ?, id, ? FROM trainer_shoes WHERE id=? AND user_id=? AND retired=0",
            (*key, w["distance_meters"], default["shoe_id"], user))
        if added.rowcount:
            conn.execute("INSERT INTO tr_run_shoe_choices VALUES (?, ?, 'default', NULL)", key)


class ShoeStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            for statement in SCHEMA:
                conn.execute(statement)
            have = {r[1] for r in conn.execute("PRAGMA table_info(trainer_imported_workouts)").fetchall()}
            for column, kind in strava.WORKOUT_COLUMNS if have else ():
                if column not in have:   # Strava's own columns (e.g. strava_deleted_at), as strava.Sync adds them
                    conn.execute(f"ALTER TABLE trainer_imported_workouts ADD COLUMN {column} {kind}")
            self._ready = True
        return conn

    def _user(self):
        user = get_current_user_id()
        if not user:
            raise Invalid("Sign in first.")
        return user

    def _commit(self):
        self.db._commit()

    # -------------------------------------------------------- shoes

    def set_default(self, shoe_id, effective_at=None):
        """A local date starts at midnight. Changes don't rewrite existing runs."""
        at = local_timestamp(effective_at or clock.today())
        if not at or (effective_at and datetime.fromisoformat(str(effective_at)).tzinfo):
            raise Invalid("Use a local date or date and time.")
        conn, user = self._conn(), self._user()
        with self.db._write_lock:
            if shoe_id is not None and not conn.execute(
                    "SELECT 1 FROM trainer_shoes WHERE id=? AND user_id=? AND retired=0", (shoe_id, user)).fetchone():
                raise Invalid("Choose an active pair from your shoes.")
            conn.execute("INSERT INTO tr_shoe_defaults VALUES (?, ?, ?) ON CONFLICT(user_id, effective_at) "
                         "DO UPDATE SET shoe_id=excluded.shoe_id", (user, at, shoe_id))
            self._commit()
        return at

    def shoes(self, include_retired=True):
        current = _default(self._conn(), self._user(), clock.local_at(datetime.now().timestamp()).isoformat())
        rows = self._conn().execute(
            """SELECT s.*, COALESCE(s.initial_miles, 0) + COALESCE(SUM(CASE WHEN w.id IS NOT NULL THEN u.distance_meters END), 0) / ? AS miles,
                      COUNT(DISTINCT w.id) AS runs, MAX(w.started_at) AS last_used
               FROM trainer_shoes s
               LEFT JOIN trainer_workout_shoes u ON u.shoe_id = s.id AND u.user_id=s.user_id
               LEFT JOIN trainer_imported_workouts w ON w.id = u.imported_workout_id AND w.user_id=s.user_id
                   AND COALESCE(w.strava_deleted_at, '') = ''
               WHERE s.user_id = ? GROUP BY s.id
               ORDER BY s.retired, last_used IS NULL, last_used DESC, s.name""",
            (speed.METERS_PER_MILE, self._user())).fetchall()
        from . import run_supplements
        whole = self._conn().execute(
            """SELECT w.external_id, u.shoe_id FROM trainer_imported_workouts w
               JOIN tr_run_shoe_choices c ON c.user_id=w.user_id AND c.workout_id=w.id
               JOIN trainer_workout_shoes u ON u.user_id=w.user_id AND u.imported_workout_id=w.id
               WHERE w.user_id=? AND c.choice IN ('default','whole') AND COALESCE(w.strava_deleted_at,'')=''""",
            (self._user(),)).fetchall()
        additions = run_supplements.totals_by_external_id(self.db, self._user(), [w["external_id"] for w in whole])
        extra = {}
        for w in whole:
            pair = w["shoe_id"]
            extra[pair] = extra.get(pair, 0) + additions.get(str(w["external_id"]), {}).get("metres", 0)
        out = []
        for r in rows:
            r = dict(r, miles=r["miles"] + extra.get(r["id"], 0) / speed.METERS_PER_MILE)
            if r["retired"] and not include_retired:
                continue
            out.append({"id": r["id"], "name": r["name"], "brand": r["brand"], "model": r["model"],
                        "default_since": current["effective_at"] if current and current["shoe_id"] == r["id"] else "",
                        "miles": round(r["miles"] or 0, 1), "runs": r["runs"], "retired": bool(r["retired"]),
                        "last_used": (r["last_used"] or "")[:10], "start_miles": r["initial_miles"] or 0,
                        "replace": (r["miles"] or 0) >= REPLACE_MILES and not r["retired"]})
        return out

    def add(self, name, brand="", model="", start_miles=0):
        name = " ".join(str(name or "").split())[:60]
        if not name:
            raise Invalid("Give the pair a name, like Pegasus 41 (blue).")
        try:
            start = float(start_miles or 0)
        except ValueError:
            raise Invalid("Starting miles is a number.") from None
        if not 0 <= start <= 2000:
            raise Invalid("Starting miles is between 0 and 2000.")
        conn = self._conn()
        if conn.execute("SELECT 1 FROM trainer_shoes WHERE user_id = ? AND name = ?", (self._user(), name)).fetchone():
            raise Invalid("You already have a pair with that name.")
        cur = conn.execute("INSERT INTO trainer_shoes (user_id, name, brand, model, initial_miles) VALUES (?, ?, ?, ?, ?)",
                           (self._user(), name, " ".join(str(brand or "").split())[:60],
                            " ".join(str(model or "").split())[:60], start))
        self._commit()
        return cur.lastrowid

    def retire(self, shoe_id, retired=True):
        cur = self._conn().execute("UPDATE trainer_shoes SET retired = ?, updated_at = CURRENT_TIMESTAMP "
                                   "WHERE id = ? AND user_id = ?", (1 if retired else 0, shoe_id, self._user()))
        if retired and cur.rowcount:
            self._conn().execute("UPDATE tr_shoe_defaults SET shoe_id=NULL WHERE user_id=? AND shoe_id=?",
                                 (self._user(), shoe_id))
        self._commit()
        if not cur.rowcount:
            raise Invalid("That pair isn't yours.")

    # -------------------------------------------------------- the after-run check-in

    def _workout(self, workout_id):
        row = self._conn().execute("SELECT * FROM trainer_imported_workouts WHERE id = ? AND user_id = ?",
                                   (workout_id, self._user())).fetchone()
        if not row:
            raise Invalid("That run isn't in your log.")
        return row

    def workout_id(self, external_id):
        row = self._conn().execute(
            "SELECT id FROM trainer_imported_workouts WHERE user_id=? AND COALESCE(strava_deleted_at,'')='' "
            "AND (external_id=? OR (source='coros' AND strava_external_id=? AND strava_external_id!=''))",
            (self._user(), str(external_id), str(external_id))).fetchone()
        return row["id"] if row else None

    def find_run(self, day=None, time=None, latest=False):
        """Only choose a single run. Two runs on the same day need a time or run id."""
        if not latest:
            try:
                day = date.fromisoformat(str(day)).isoformat()
            except ValueError:
                raise Invalid("Give the local run date or its run ID.") from None
        rows = self._conn().execute(
            f"""SELECT w.id, w.started_at_local, w.started_at FROM trainer_imported_workouts w
                WHERE user_id=? AND COALESCE(strava_deleted_at,'')=''
                  AND lower(activity_type) IN ({",".join("?" * len(RUN_TYPES))})
                  AND NOT EXISTS (SELECT 1 FROM tr_run_shoe_choices c
                                  WHERE c.user_id=w.user_id AND c.workout_id=w.id AND c.copy_of IS NOT NULL)
                  AND (? OR substr(started_at,1,10) BETWEEN date(?, '-1 day') AND date(?, '+1 day'))""",
            (self._user(), *RUN_TYPES, latest, day, day))
        matches = [(start, row["id"]) for row in rows if (start := _start(row))
                   and (latest or start[:10] == day) and (not time or start[11:16] == time)]
        if latest and matches:
            last = max(matches)[0]
            matches = [m for m in matches if m[0] == last]
        if len(matches) != 1:
            raise Invalid("No matching run." if not matches else "Which run? Give its local start time or run ID.")
        return matches[0][1]

    def waiting(self, limit=3, today=None):
        """Automatic shoes do not count as feedback. Keep offering the normal check-in until answered or skipped."""
        since = ((today or clock.today()) - timedelta(days=ASK_DAYS)).isoformat()
        rows = self._conn().execute(
            f"""SELECT w.*, c.choice FROM trainer_imported_workouts w
                LEFT JOIN tr_run_shoe_choices c ON c.user_id=w.user_id AND c.workout_id=w.id
                WHERE w.user_id = ? AND lower(w.activity_type) IN ({",".join("?" * len(RUN_TYPES))})
                  AND substr(w.started_at, 1, 10) >= ?
                  AND COALESCE(w.strava_deleted_at, '') = ''
                  AND (c.choice='default' OR (c.choice IS NULL AND NOT EXISTS (
                        SELECT 1 FROM trainer_workout_shoes u WHERE u.imported_workout_id = w.id)))
                  AND NOT EXISTS (SELECT 1 FROM trainer_run_reflections f WHERE f.imported_workout_id = w.id
                                  AND f.user_id = w.user_id)
                  AND NOT EXISTS (SELECT 1 FROM tr_run_checkin_skips k WHERE k.workout_id = w.id AND k.user_id = w.user_id)
                ORDER BY w.started_at DESC LIMIT ?""",
            (self._user(), *RUN_TYPES, since, limit)).fetchall()
        return [dict(self._run(r), assigned=self.for_run(r["id"]) if r["choice"] == "default" else None)
                for r in rows]

    def _run(self, w):
        day = (w["started_at"] or "")[:10]
        try:
            label = date.fromisoformat(day).strftime("%a %b %-d")
        except ValueError:
            label = day
        return {"workout_id": w["id"], "external_id": w["external_id"] if w["source"] == "strava" else "",
                "title": w["title"] or "Run", "day": day, "day_label": label, "miles": _miles(w["distance_meters"])}

    def from_strava(self, days=30):
        with self.db._write_lock:
            return self._import_gear(days)

    def _import_gear(self, days):
        """The shoes he picked in Strava go on his runs (Dec 2026: Trainer no longer asks after each run). Matched
        to his Dieter shoe by name, ignoring case; a pair Dieter doesn't know yet is added. Runs that already have
        a pair are left alone. Returns how many runs got one."""
        conn, user = self._conn(), self._user()
        since = (clock.today() - timedelta(days=days)).isoformat()
        rows = conn.execute(
            f"""SELECT w.id, w.gear_name, w.distance_meters FROM trainer_imported_workouts w
                WHERE w.user_id = ? AND COALESCE(w.strava_deleted_at, '') = '' AND COALESCE(w.gear_name, '') != '' AND substr(w.started_at, 1, 10) >= ?
                  AND lower(COALESCE(w.activity_type, '')) IN ({", ".join("?" for _ in RUN_TYPES)})
                  AND NOT EXISTS (SELECT 1 FROM tr_run_shoe_choices c WHERE c.user_id=w.user_id AND c.workout_id=w.id)
                  AND NOT EXISTS (SELECT 1 FROM trainer_workout_shoes u WHERE u.imported_workout_id = w.id)""",
            (user, since, *RUN_TYPES)).fetchall()
        if not rows:
            return 0
        pairs = {r["name"].strip().lower(): None if r["retired"] else r["id"] for r in conn.execute(
            "SELECT id, name, retired FROM trainer_shoes WHERE user_id = ?", (user,))}
        added = 0
        for row in rows:
            name = " ".join(row["gear_name"].split())[:80]
            if name.lower() in pairs and pairs[name.lower()] is None:
                continue
            shoe_id = pairs.get(name.lower())
            if not shoe_id:
                shoe_id = conn.execute("INSERT INTO trainer_shoes (user_id, name, brand, model, initial_miles) "
                                       "VALUES (?, ?, '', '', 0)", (user, name)).lastrowid
                pairs[name.lower()] = shoe_id
            conn.execute("INSERT INTO trainer_workout_shoes (imported_workout_id, user_id, shoe_id, distance_meters) "
                         "VALUES (?, ?, ?, ?)", (row["id"], user, shoe_id, row["distance_meters"]))
            added += 1
        self._commit()
        return added

    def count_waiting(self):
        return len(self.waiting(limit=20))

    def replace(self, workout_id, segments):
        """Replace one run only. An empty list deliberately opts out, even on reimport."""
        conn, user = self._conn(), self._user()
        with self.db._write_lock:
            w = self._workout(workout_id)
            if w["strava_deleted_at"] or (w["activity_type"] or "").lower() not in RUN_TYPES:
                raise Invalid("Choose a run in your log.")
            copy = conn.execute("SELECT copy_of FROM tr_run_shoe_choices WHERE user_id=? AND workout_id=?",
                                (user, workout_id)).fetchone()
            if copy and copy["copy_of"]:
                workout_id = copy["copy_of"]
                w = self._workout(workout_id)
            rows = []
            for segment in segments:
                pair = segment.get("shoe_id")
                if not conn.execute("SELECT 1 FROM trainer_shoes WHERE id=? AND user_id=?", (pair, user)).fetchone():
                    raise Invalid("That pair isn't yours.")
                distance = w["distance_meters"] if len(segments) == 1 else segment.get("distance_meters")
                if len(segments) > 1 and (not distance or not isfinite(distance) or distance <= 0):
                    raise Invalid("Give each part of the run a positive distance.")
                rows.append((user, workout_id, pair, distance, segment.get("segment_label", "")))
            if len(rows) > 1 and w["distance_meters"] and sum(r[3] for r in rows) > w["distance_meters"] + 1:
                raise Invalid("Those shoe distances exceed the run distance.")
            choice = "split" if len(rows) > 1 else "whole" if rows else "none"
            conn.execute("INSERT OR REPLACE INTO tr_run_shoe_choices VALUES (?, ?, ?, NULL)",
                         (user, workout_id, choice))
            conn.execute("DELETE FROM trainer_workout_shoes WHERE user_id=? AND imported_workout_id=?", (user, workout_id))
            conn.executemany("INSERT INTO trainer_workout_shoes "
                             "(user_id, imported_workout_id, shoe_id, distance_meters, segment_label) "
                             "VALUES (?, ?, ?, ?, ?)", rows)
            self._commit()

    def save(self, workout_id, shoe_id=None, feel=None, note="", clear=False, *, clear_feel=False):
        with self.db._write_lock:
            self._save(workout_id, shoe_id, feel, note, clear, clear_feel)

    def _save(self, workout_id, shoe_id, feel, note, clear, clear_feel):
        """Save the check-in: the pair (the whole run on it), how it felt and a note. Saving again replaces it."""
        self._workout(workout_id)
        conn = self._conn()
        note = " ".join(str(note or "").split())[:8000]
        rpe = None
        if feel not in (None, ""):
            if clear_feel or type(feel) not in (int, str):
                raise Invalid("Choose one effort from 1 to 10 or clear it.")
            try:
                rpe = int(feel)
            except ValueError:
                raise Invalid("How it felt is 1 to 10.") from None
            if not 1 <= rpe <= 10:
                raise Invalid("How it felt is 1 to 10.")
        if clear or shoe_id:
            self.replace(workout_id, [] if clear else [{"shoe_id": shoe_id}])
        if rpe is not None or note or clear_feel:
            old = conn.execute("SELECT id FROM trainer_run_reflections WHERE imported_workout_id = ? AND user_id = ? "
                               "ORDER BY id DESC LIMIT 1", (workout_id, self._user())).fetchone()
            if old:
                conn.execute("UPDATE trainer_run_reflections SET "
                             "rpe = CASE WHEN ? THEN NULL ELSE COALESCE(?, rpe) END, notes = CASE WHEN ? != '' "
                             "THEN ? ELSE notes END, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (clear_feel, rpe, note, note, old["id"]))
                reflection_id = old["id"]
            elif rpe is not None or note:
                reflection_id = conn.execute(
                    "INSERT INTO trainer_run_reflections (imported_workout_id, user_id, rpe, notes) "
                    "VALUES (?, ?, ?, ?)", (workout_id, self._user(), rpe, note)).lastrowid
        conn.execute("DELETE FROM tr_run_checkin_skips WHERE workout_id = ? AND user_id = ?", (workout_id, self._user()))
        self._commit()
        if rpe is not None or note:
            injuries.capture_reflection(self.db, self._user(), reflection_id)

    def skip(self, workout_id):
        self._workout(workout_id)
        self._conn().execute("INSERT OR IGNORE INTO tr_run_checkin_skips (user_id, workout_id) VALUES (?, ?)",
                             (self._user(), workout_id))
        self._commit()

    def for_run(self, workout_id):
        """{shoe, feel, feel_label, note} saved for a run (empty values when nothing is)."""
        conn = self._conn()
        choice = conn.execute("SELECT choice, copy_of FROM tr_run_shoe_choices WHERE user_id=? AND workout_id=?",
                              (self._user(), workout_id)).fetchone()
        pairs = conn.execute("SELECT s.id, s.name FROM trainer_workout_shoes u JOIN trainer_shoes s "
                             "ON s.id = u.shoe_id AND s.user_id=u.user_id "
                             "WHERE u.imported_workout_id = ? AND u.user_id = ? ORDER BY u.id",
                             ((choice and choice["copy_of"]) or workout_id, self._user())).fetchall()
        ref = conn.execute("SELECT rpe, notes FROM trainer_run_reflections WHERE imported_workout_id = ? AND user_id = ? "
                           "ORDER BY id DESC LIMIT 1", (workout_id, self._user())).fetchone()
        rpe = ref["rpe"] if ref else None
        label = ""
        if rpe:
            label = FEELS.get(rpe) or FEELS[max(k for k in FEELS if k <= rpe)]
        return {"shoe_id": pairs[0]["id"] if len(pairs) == 1 else None,
                "shoe": ", ".join(p["name"] for p in pairs), "feel": rpe,
                "no_shoes": bool(choice and choice["choice"] == "none"),
                "feel_label": label, "note": (ref["notes"] if ref else "") or ""}
