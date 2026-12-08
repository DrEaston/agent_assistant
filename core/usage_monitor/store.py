"""SQLite persistence for provider-neutral usage readings.

Tables are made on first use, after the live database has been restored. Unknown
values remain NULL; allowances and credits are never combined.
"""

import json


SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    last_success REAL,
    last_attempt REAL NOT NULL,
    unavailable_reason TEXT DEFAULT '',
    UNIQUE(user_id, provider, source_kind)
);
CREATE TABLE IF NOT EXISTS usage_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    observed_at REAL NOT NULL,
    received_at REAL NOT NULL,
    provider TEXT NOT NULL,
    product_pool TEXT NOT NULL,
    period_kind TEXT NOT NULL,
    remaining_percent REAL,
    reset_at REAL,
    credit_balance REAL,
    credit_unit TEXT,
    availability TEXT NOT NULL,
    unavailable_reason TEXT DEFAULT '',
    window_identity TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_snapshots_lookup
    ON usage_snapshots (user_id, provider, product_pool, period_kind, observed_at DESC);
CREATE TABLE IF NOT EXISTS usage_warning_settings (
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    period_kind TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(user_id, provider, period_kind, threshold)
);
CREATE TABLE IF NOT EXISTS usage_warnings_sent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    period_kind TEXT NOT NULL,
    window_identity TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    snapshot_id INTEGER NOT NULL,
    sent_at REAL NOT NULL,
    UNIQUE(user_id, provider, period_kind, window_identity, threshold)
);
CREATE TABLE IF NOT EXISTS usage_warning_settings_v2 (
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    product TEXT NOT NULL,
    product_pool TEXT NOT NULL,
    usage_kind TEXT NOT NULL,
    period_kind TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(user_id,provider,product,product_pool,usage_kind,period_kind,threshold)
);
CREATE TABLE IF NOT EXISTS usage_warnings_sent_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    product TEXT NOT NULL,
    product_pool TEXT NOT NULL,
    usage_kind TEXT NOT NULL,
    period_kind TEXT NOT NULL,
    window_identity TEXT NOT NULL,
    threshold INTEGER NOT NULL,
    snapshot_id INTEGER NOT NULL,
    sent_at REAL NOT NULL,
    UNIQUE(user_id,provider,product,product_pool,usage_kind,period_kind,window_identity,threshold)
);
"""


class UsageStore:
    def __init__(self, db):
        self.db, self._ready = db, False

    def _conn(self):
        conn = self.db.connect()
        if not self._ready:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(usage_snapshots)")}
            additions = {
                "product": "TEXT NOT NULL DEFAULT 'shared_agent_pool'",
                "usage_kind": "TEXT NOT NULL DEFAULT 'allowance'",
                "spend_amount": "REAL",
                "currency": "TEXT",
            }
            for name, declaration in additions.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE usage_snapshots ADD COLUMN {name} {declaration}")
            conn.execute(
                """INSERT OR IGNORE INTO usage_warning_settings_v2
                   (user_id,provider,product,product_pool,usage_kind,period_kind,threshold,enabled)
                   SELECT user_id,provider,'shared_agent_pool','*','allowance',period_kind,threshold,enabled
                   FROM usage_warning_settings"""
            )
            self.db._commit()
            self._ready = True
        return conn

    def add(self, user_id, reading, received_at):
        conn = self._conn()
        source = conn.execute(
            "SELECT id FROM usage_sources WHERE user_id=? AND provider=? AND source_kind=?",
            [user_id, reading["provider"], reading["source_kind"]],
        ).fetchone()
        success = reading["observed_at"] if reading["availability"] == "current" else None
        if source:
            source_id = source["id"]
            conn.execute(
                "UPDATE usage_sources SET last_success=COALESCE(?, last_success), last_attempt=?, unavailable_reason=? WHERE id=?",
                [success, received_at, reading["unavailable_reason"], source_id],
            )
        else:
            cur = conn.execute(
                "INSERT INTO usage_sources (user_id,provider,source_kind,last_success,last_attempt,unavailable_reason) VALUES (?,?,?,?,?,?)",
                [user_id, reading["provider"], reading["source_kind"], success, received_at,
                 reading["unavailable_reason"]],
            )
            source_id = cur.lastrowid
        cur = conn.execute(
            """INSERT INTO usage_snapshots
               (user_id,source_id,observed_at,received_at,provider,product_pool,period_kind,
                remaining_percent,reset_at,credit_balance,credit_unit,availability,
                unavailable_reason,window_identity,payload,product,usage_kind,spend_amount,currency)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [user_id, source_id, reading["observed_at"], received_at, reading["provider"],
             reading["product_pool"], reading["period_kind"], reading["remaining_percent"],
             reading["reset_at"], reading["credit_balance"], reading["credit_unit"],
             reading["availability"], reading["unavailable_reason"], reading["window_identity"],
             json.dumps(reading["payload"], sort_keys=True, separators=(",", ":")),
             reading["product"], reading["usage_kind"], reading["spend_amount"], reading["currency"]],
        )
        self.db._commit()
        return self.get(cur.lastrowid, user_id)

    def get(self, snapshot_id, user_id):
        row = self._conn().execute(
            "SELECT * FROM usage_snapshots WHERE id=? AND user_id=?", [snapshot_id, user_id]
        ).fetchone()
        return self._out(row) if row else None

    def history(self, user_id, provider, product_pool=None, period_kind=None, limit=100):
        sql = "SELECT * FROM usage_snapshots WHERE user_id=? AND provider=?"
        args = [user_id, provider]
        if product_pool is not None:
            sql, args = sql + " AND product_pool=?", args + [product_pool]
        if period_kind is not None:
            sql, args = sql + " AND period_kind=?", args + [period_kind]
        rows = self._conn().execute(sql + " ORDER BY observed_at DESC, id DESC LIMIT ?", args + [limit]).fetchall()
        return [self._out(row) for row in rows]

    def configure_warnings(self, user_id, provider, period_kind, settings,
                           product="shared_agent_pool", product_pool="*", usage_kind="allowance"):
        conn = self._conn()
        for threshold, enabled in settings.items():
            conn.execute(
                """INSERT INTO usage_warning_settings_v2
                   (user_id,provider,product,product_pool,usage_kind,period_kind,threshold,enabled)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(user_id,provider,product,product_pool,usage_kind,period_kind,threshold)
                   DO UPDATE SET enabled=excluded.enabled""",
                [user_id, provider, product, product_pool, usage_kind, period_kind, threshold, int(enabled)],
            )
        self.db._commit()
        rows = conn.execute(
            """SELECT threshold,enabled FROM usage_warning_settings_v2
               WHERE user_id=? AND provider=? AND product=? AND product_pool=?
               AND usage_kind=? AND period_kind=? ORDER BY threshold DESC""",
            [user_id, provider, product, product_pool, usage_kind, period_kind],
        ).fetchall()
        return {row["threshold"]: bool(row["enabled"]) for row in rows}

    def warning_settings(self, user_id, provider, product="shared_agent_pool",
                         product_pool="*", usage_kind="allowance"):
        rows = self._conn().execute(
            """SELECT period_kind,threshold,enabled FROM usage_warning_settings_v2
               WHERE user_id=? AND provider=? AND product=? AND usage_kind=?
               AND product_pool IN (?, '*') ORDER BY product_pool DESC""",
            [user_id, provider, product, usage_kind, product_pool],
        ).fetchall()
        return {(row["period_kind"], row["threshold"]): bool(row["enabled"]) for row in rows}

    def warning_sent(self, user_id, reading, threshold, sent_at):
        """Remember a delivered warning. The unique key makes retries harmless."""
        conn = self._conn()
        cur = conn.execute(
            """INSERT OR IGNORE INTO usage_warnings_sent_v2
               (user_id,provider,product,product_pool,usage_kind,period_kind,
                window_identity,threshold,snapshot_id,sent_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [user_id, reading["provider"], reading["product"], reading["product_pool"],
             reading["usage_kind"], reading["period_kind"], reading["window_identity"],
             threshold, reading["id"], sent_at],
        )
        self.db._commit()
        return cur.rowcount == 1

    @staticmethod
    def _out(row):
        item = dict(row)
        item["payload"] = json.loads(item["payload"])
        return item
