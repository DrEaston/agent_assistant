"""Small, append-only project time ledger shared by Assistant pages and connector."""

from datetime import datetime, timedelta, timezone

from database import get_current_user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS project_time_logs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, project_id INTEGER,
 action_id INTEGER, diligence_nct_id TEXT, hours REAL NOT NULL CHECK(hours > 0), note TEXT DEFAULT '',
 logged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_project_time_logs_user_project
 ON project_time_logs(user_id, project_id, logged_at);
"""


class TimeStore:
    def __init__(self, db):
        self.db = db

    def _conn(self):
        # Repeating executescript on reads can commit another request's pending writes.
        return self.db.run_schema_once("assistant_time_tracking", SCHEMA, self._upgrade)

    @staticmethod
    def _upgrade(conn):
        columns = {r[1] for r in conn.execute("PRAGMA table_info(recommended_actions)")}
        if "estimated_hours" not in columns:
            conn.execute("ALTER TABLE recommended_actions ADD COLUMN estimated_hours REAL")

    @staticmethod
    def _hours(value, allow_empty=False):
        if allow_empty and (value is None or str(value).strip() == ""):
            return None
        try:
            hours = round(float(value), 2)
        except (TypeError, ValueError):
            raise ValueError("Hours must be a number.") from None
        if hours <= 0 or hours > 1000:
            raise ValueError("Hours must be more than 0 and no more than 1,000.")
        return hours

    def set_estimate(self, project_id, action_id, hours):
        conn = self._conn()
        action = conn.execute("SELECT project_id FROM recommended_actions WHERE id=?", (action_id,)).fetchone()
        if not action or action["project_id"] != project_id:
            raise ValueError("That action is not in this project.")
        value = self._hours(hours, allow_empty=True)
        conn.execute("UPDATE recommended_actions SET estimated_hours=? WHERE id=?", (value, action_id))
        self.db._commit()
        return value

    def log(self, project_id, hours, action_id=None, note="", diligence_nct_id=None, logged_at=None):
        conn, user_id = self._conn(), get_current_user_id()
        if action_id is not None:
            action = conn.execute("SELECT project_id FROM recommended_actions WHERE id=?", (action_id,)).fetchone()
            if not action or action["project_id"] != project_id:
                raise ValueError("That action is not in this project.")
        value = self._hours(hours)
        stamp = logged_at or datetime.now(timezone.utc).isoformat()
        cursor = conn.execute("INSERT INTO project_time_logs "
                              "(user_id,project_id,action_id,diligence_nct_id,hours,note,logged_at) "
                              "VALUES (?,?,?,?,?,?,?)",
                              (user_id, project_id, action_id, diligence_nct_id, value,
                               str(note or "").strip()[:500], stamp))
        self.db._commit()
        return cursor.lastrowid

    def diligence_average(self):
        """Average logged hours for diligence records that have a substantive memo."""
        row = self._conn().execute("""
            SELECT AVG(hours) average_hours, COUNT(*) completed_memos FROM (
              SELECT l.diligence_nct_id, SUM(l.hours) hours
              FROM project_time_logs l JOIN diligence_notes n
                ON n.user_id=l.user_id AND n.nct_id=l.diligence_nct_id
              WHERE l.user_id=? AND l.diligence_nct_id IS NOT NULL
                AND (n.biology!='' OR n.design_stats!='' OR n.financial_context!='' OR n.falsification!='')
              GROUP BY l.diligence_nct_id
            )
        """, (get_current_user_id(),)).fetchone()
        return {"average_hours_per_memo": round(row["average_hours"], 2) if row["average_hours"] is not None else None,
                "timed_memos": row["completed_memos"]}

    def rollup(self, project_id):
        conn, user_id = self._conn(), get_current_user_id()
        monday = (datetime.now(timezone.utc) - timedelta(days=datetime.now(timezone.utc).weekday())).date().isoformat()
        action_rows = conn.execute(
            "SELECT a.id,a.status,a.estimated_hours,COALESCE(SUM(l.hours),0) logged "
            "FROM recommended_actions a LEFT JOIN project_time_logs l ON l.action_id=a.id AND l.user_id=? "
            "WHERE a.project_id=? GROUP BY a.id", (user_id, project_id)).fetchall()
        total = conn.execute("SELECT COALESCE(SUM(hours),0) FROM project_time_logs WHERE user_id=? AND project_id=?",
                             (user_id, project_id)).fetchone()[0]
        week = conn.execute("SELECT COALESCE(SUM(hours),0) FROM project_time_logs "
                            "WHERE user_id=? AND project_id=? AND date(logged_at)>=?",
                            (user_id, project_id, monday)).fetchone()[0]
        samples = [r for r in action_rows if r["status"] == "done" and r["estimated_hours"] and r["logged"] > 0]
        estimated = sum(r["estimated_hours"] or 0 for r in action_rows if r["status"] == "open")
        calibration = (sum(r["logged"] for r in samples) / sum(r["estimated_hours"] for r in samples)
                       if len(samples) >= 2 else None)
        return {"estimated_remaining": round(estimated, 2), "logged_total": round(total, 2),
                "logged_this_week": round(week, 2),
                "calibration_factor": round(calibration, 2) if calibration is not None else None,
                "calibration_samples": len(samples)}

    def action_logged(self, action_id):
        row = self._conn().execute("SELECT COALESCE(SUM(hours),0) total FROM project_time_logs "
                                   "WHERE user_id=? AND action_id=?", (get_current_user_id(), action_id)).fetchone()
        return round(row["total"], 2)
