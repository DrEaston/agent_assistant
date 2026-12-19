"""Owner-scoped additive persistence for diligence records and immutable events."""

from __future__ import annotations

import hashlib
import json

from database import get_current_user_id

from .adapter import normalize_nct_id


class DiligenceStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS diligence_trials (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, nct_id TEXT NOT NULL,
                    protocol_json TEXT NOT NULL, source_updated TEXT DEFAULT '', fetched_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    ticker TEXT DEFAULT '', mechanism TEXT DEFAULT '', archived INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (user_id, nct_id));
                CREATE TABLE IF NOT EXISTS diligence_notes (
                    user_id INTEGER NOT NULL, nct_id TEXT NOT NULL, biology TEXT DEFAULT '', design_stats TEXT DEFAULT '',
                    financial_context TEXT DEFAULT '', falsification TEXT DEFAULT '', cash_m REAL, quarterly_burn_m REAL,
                    verdict TEXT DEFAULT '', probability REAL, thesis TEXT DEFAULT '', paper_size REAL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_id, nct_id));
                CREATE TABLE IF NOT EXISTS diligence_locks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, nct_id TEXT NOT NULL,
                    verdict TEXT NOT NULL, probability REAL NOT NULL, thesis TEXT DEFAULT '', paper_size REAL,
                    protocol_hash TEXT NOT NULL, locked_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS diligence_resolutions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, nct_id TEXT NOT NULL,
                    lock_id INTEGER NOT NULL, outcome INTEGER NOT NULL, brier_score REAL NOT NULL,
                    source_note TEXT DEFAULT '', correction_of INTEGER, resolved_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE INDEX IF NOT EXISTS idx_diligence_trials_owner ON diligence_trials(user_id, nct_id);
                CREATE INDEX IF NOT EXISTS idx_diligence_locks_owner ON diligence_locks(user_id, nct_id);
                CREATE INDEX IF NOT EXISTS idx_diligence_resolutions_owner ON diligence_resolutions(user_id, nct_id);
            """)
            self.db._commit()
            self._ready = True
        return conn

    def _user(self):
        user_id = get_current_user_id()
        if not user_id:
            raise PermissionError("Sign in to use CNS Diligence.")
        return int(user_id)

    def save_trial(self, trial):
        user_id = self._user()
        nct_id = normalize_nct_id(trial.get("nct_id"))
        snapshot = json.dumps(trial, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        self._conn().execute("""INSERT INTO diligence_trials (user_id, nct_id, protocol_json, source_updated)
            VALUES (?, ?, ?, ?) ON CONFLICT(user_id, nct_id) DO UPDATE SET protocol_json = excluded.protocol_json,
            source_updated = excluded.source_updated, fetched_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP""",
            (user_id, nct_id, snapshot, str(trial.get("source_updated") or "")[:40]))
        self.db._commit()
        return self.trial(nct_id)

    def trial(self, nct_id):
        row = self._conn().execute("SELECT * FROM diligence_trials WHERE user_id = ? AND nct_id = ?",
                                   (self._user(), normalize_nct_id(nct_id))).fetchone()
        return self._trial(row) if row else None

    def trials(self, include_archived=False):
        sql = "SELECT * FROM diligence_trials WHERE user_id = ?"
        if not include_archived:
            sql += " AND archived = 0"
        return [self._trial(row) for row in self._conn().execute(sql + " ORDER BY nct_id", (self._user(),)).fetchall()]

    @staticmethod
    def _trial(row):
        result = dict(row)
        result["protocol"] = json.loads(result.pop("protocol_json"))
        return result

    def protocol_hash(self, nct_id):
        row = self._conn().execute("SELECT protocol_json FROM diligence_trials WHERE user_id = ? AND nct_id = ?",
                                   (self._user(), normalize_nct_id(nct_id))).fetchone()
        return hashlib.sha256(row["protocol_json"].encode()).hexdigest() if row else None
