import json
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS cost_snapshots (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, status TEXT NOT NULL,
 collected_at REAL NOT NULL, observed_through TEXT DEFAULT '', payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cost_snapshots_owner_time ON cost_snapshots(user_id, collected_at DESC);
"""


class CostStore:
    """Immutable attempts; a failure never replaces the latest successful figures."""

    RETENTION_SECONDS = 70 * 86400

    def __init__(self, db):
        self.db = db

    def _conn(self):
        return self.db.run_schema_once("cost-monitor-v1", SCHEMA)

    def save(self, user_id, status, payload, now=None):
        now = float(now if now is not None else time.time())
        self._conn().execute(
            "INSERT INTO cost_snapshots(user_id,status,collected_at,observed_through,payload_json) VALUES(?,?,?,?,?)",
            [user_id, status, now, payload.get("observed_through", ""), json.dumps(payload, separators=(",", ":"))],
        )
        self._conn().execute("DELETE FROM cost_snapshots WHERE collected_at < ?", [now - self.RETENTION_SECONDS])
        self.db._commit()

    @staticmethod
    def _out(row):
        if not row:
            return None
        value = json.loads(row["payload_json"])
        value.update(status=row["status"], collected_at=row["collected_at"])
        return value

    def current(self, user_id):
        conn = self._conn()
        good = conn.execute("SELECT * FROM cost_snapshots WHERE user_id=? AND status='current' "
                            "ORDER BY collected_at DESC, id DESC LIMIT 1", [user_id]).fetchone()
        attempt = conn.execute("SELECT * FROM cost_snapshots WHERE user_id=? ORDER BY collected_at DESC, id DESC LIMIT 1",
                               [user_id]).fetchone()
        return {"snapshot": self._out(good), "latest_attempt": self._out(attempt)}

    def last_attempt_at(self, user_id):
        row = self._conn().execute("SELECT MAX(collected_at) AS at FROM cost_snapshots WHERE user_id=?",
                                   [user_id]).fetchone()
        return float(row["at"] or 0)

    def successful(self, user_id, limit=8):
        """Newest successful snapshots, used to detect first threshold crossings."""
        rows = self._conn().execute(
            "SELECT * FROM cost_snapshots WHERE user_id=? AND status='current' "
            "ORDER BY collected_at DESC, id DESC LIMIT ?", [user_id, int(limit)]
        ).fetchall()
        return [self._out(row) for row in rows]

    def view(self, user_id, now=None):
        result = self.current(user_id)
        snapshot = result["snapshot"]
        if snapshot:
            age = float(now if now is not None else time.time()) - snapshot["collected_at"]
            snapshot["freshness"] = "stale" if age > 48 * 3600 else "current"
            snapshot["age_hours"] = max(0, int(age // 3600))
        return result
