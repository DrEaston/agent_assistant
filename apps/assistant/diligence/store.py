"""Owner-scoped additive persistence for diligence records and immutable events."""

from __future__ import annotations

import hashlib
import json
import re

from database import get_current_user_id

from .adapter import TrialError, normalize_nct_id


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

    def overview(self):
        """Owner-only watchlist rows plus calibration totals for the overview page."""
        user_id = self._user()
        rows = self._conn().execute("""
            SELECT t.*, n.verdict, n.probability, l.probability AS locked_probability, l.locked_at,
                   r.brier_score, r.resolved_at
            FROM diligence_trials t
            LEFT JOIN diligence_notes n ON n.user_id=t.user_id AND n.nct_id=t.nct_id
            LEFT JOIN diligence_locks l ON l.id=(SELECT id FROM diligence_locks WHERE user_id=t.user_id AND nct_id=t.nct_id ORDER BY id DESC LIMIT 1)
            LEFT JOIN diligence_resolutions r ON r.id=(SELECT id FROM diligence_resolutions WHERE user_id=t.user_id AND nct_id=t.nct_id ORDER BY id DESC LIMIT 1)
            WHERE t.user_id=? AND t.archived=0 ORDER BY t.nct_id
        """, (user_id,)).fetchall()
        trials = []
        for row in rows:
            item = self._trial(row)
            protocol = item["protocol"]
            item["search_text"] = " ".join(str(protocol.get(key) or "") for key in
                                               ("nct_id", "title", "sponsor", "status", "phase")).lower()
            trials.append(item)
        resolved = [item["brier_score"] for item in trials if item.get("brier_score") is not None]
        memos = self._conn().execute("""SELECT COUNT(*) FROM diligence_notes WHERE user_id=? AND
            (biology!='' OR design_stats!='' OR financial_context!='' OR falsification!='')""", (user_id,)).fetchone()[0]
        return trials, {"memos": memos, "locked": sum(bool(item.get("locked_at")) for item in trials),
                        "mean_brier": sum(resolved) / len(resolved) if resolved else None}

    NOTE_FIELDS = ("biology", "design_stats", "financial_context", "falsification")
    NOTE_LIMIT = 10000

    def notes(self, nct_id):
        """The saved working notes for one of the owner's trials (empty defaults when nothing is saved yet)."""
        nct_id = normalize_nct_id(nct_id)
        row = self._conn().execute("SELECT * FROM diligence_notes WHERE user_id = ? AND nct_id = ?",
                                   (self._user(), nct_id)).fetchone()
        saved = dict(row) if row else {}
        result = {field: saved.get(field) or "" for field in self.NOTE_FIELDS}
        result.update(cash_m=saved.get("cash_m"), quarterly_burn_m=saved.get("quarterly_burn_m"),
                      updated_at=saved.get("updated_at"))
        return result

    @staticmethod
    def _amount(value, label):
        text = str(value if value is not None else "").strip().replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError as exc:
            raise TrialError(f"{label} must be a number in millions.") from exc
        if number != number or number in (float("inf"), float("-inf")) or number < 0:
            raise TrialError(f"{label} must be zero or more.")
        return number

    def save_notes(self, nct_id, biology="", design_stats="", financial_context="", falsification="",
                   cash_m=None, quarterly_burn_m=None):
        """Save the four note pads and optional cash/burn. Draft verdict and lock events are never touched."""
        user_id = self._user()
        nct_id = normalize_nct_id(nct_id)
        if not self.trial(nct_id):
            raise TrialError("That trial is not on your watchlist.")
        values = [str(v or "").replace("\r\n", "\n").strip()[:self.NOTE_LIMIT]
                  for v in (biology, design_stats, financial_context, falsification)]
        cash = self._amount(cash_m, "Cash")
        burn = self._amount(quarterly_burn_m, "Quarterly burn")
        self._conn().execute("""INSERT INTO diligence_notes (user_id, nct_id, biology, design_stats, financial_context,
            falsification, cash_m, quarterly_burn_m) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, nct_id) DO UPDATE SET biology = excluded.biology, design_stats = excluded.design_stats,
            financial_context = excluded.financial_context, falsification = excluded.falsification,
            cash_m = excluded.cash_m, quarterly_burn_m = excluded.quarterly_burn_m, updated_at = CURRENT_TIMESTAMP""",
            (user_id, nct_id, *values, cash, burn))
        self.db._commit()
        return self.notes(nct_id)

    def save_labels(self, nct_id, ticker="", mechanism=""):
        """Correct the ticker and mechanism, which ClinicalTrials.gov does not reliably supply."""
        nct_id = normalize_nct_id(nct_id)
        ticker = str(ticker or "").strip().upper()
        if ticker and not re.fullmatch(r"[A-Z0-9.\-]{1,10}", ticker):
            raise TrialError("A ticker is up to 10 letters, numbers, dots or dashes.")
        mechanism = " ".join(str(mechanism or "").split())[:160]
        cursor = self._conn().execute("""UPDATE diligence_trials SET ticker = ?, mechanism = ?,
            updated_at = CURRENT_TIMESTAMP WHERE user_id = ? AND nct_id = ?""",
            (ticker, mechanism, self._user(), nct_id))
        self.db._commit()
        if not cursor.rowcount:
            raise TrialError("That trial is not on your watchlist.")
        return self.trial(nct_id)
