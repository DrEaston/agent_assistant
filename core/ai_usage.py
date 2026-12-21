"""Per-person and global AI budgets, shared by every app's AI edge."""
import contextvars
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from database import get_current_user_id

DEFAULT_DAILY_LIMIT = 20
LIMIT_MESSAGE = "You've used today's AI requests. Dieter will be ready for you again tomorrow."
GLOBAL_LIMIT_MESSAGE = "Dieter's shared AI allowance is used for today. It'll be ready again tomorrow."
GLOBAL_LIMIT_ENV = "DIETER_NON_OWNER_AI_DAILY_LIMIT"
PROVIDER_UNAVAILABLE_MESSAGE = ("AI assistance is temporarily unavailable. "
                                "You can still create, edit, and share manually.")
DIETER_TIME_ZONE = ZoneInfo("America/Phoenix")
_db = None
_admitted = contextvars.ContextVar("ai_usage_admitted", default=None)
_admission_lock = threading.RLock()

class DailyAILimitReached(RuntimeError): pass
class ProviderUnavailable(RuntimeError): pass

def configure(db):
    global _db
    _db = db
    _admitted.set(None)

def _conn():
    if _db is None: return None
    conn = _db.connect()
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_daily_usage (
        user_id INTEGER NOT NULL, usage_date TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
        input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
        estimated_cost_usd REAL NOT NULL DEFAULT 0, PRIMARY KEY(user_id, usage_date),
        FOREIGN KEY(user_id) REFERENCES users(id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_user_limits (
        user_id INTEGER PRIMARY KEY, daily_limit INTEGER NOT NULL DEFAULT 20,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(user_id) REFERENCES users(id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_daily_denials (
        usage_date TEXT NOT NULL, user_id INTEGER NOT NULL, reason TEXT NOT NULL,
        denied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_provider_incidents (
        provider TEXT PRIMARY KEY, unavailable_since REAL, recovered_at REAL, alert_key TEXT DEFAULT '')""")
    return conn

def _today():
    return datetime.now(DIETER_TIME_ZONE).date().isoformat()

def _global_limit():
    raw = (os.getenv(GLOBAL_LIMIT_ENV) or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 <= value <= 1_000_000 else None

def _deny(conn, user_id, day, reason, message):
    conn.execute("INSERT INTO ai_daily_denials(usage_date,user_id,reason) VALUES (?,?,?)", (day, user_id, reason))
    _db._commit()
    raise DailyAILimitReached(message)

def _metered_user(conn, user_id):
    if not user_id: return False
    user = conn.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    if not user or user["role"] == "admin": return False
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_memberships'").fetchone()
    return bool(exists and conn.execute(
        "SELECT 1 FROM app_memberships WHERE user_id=? AND app='kitchen' AND status='active'", (user_id,)
    ).fetchone())

def check():
    conn, user_id = _conn(), get_current_user_id()
    if conn is None or not _metered_user(conn, user_id): return
    day = _today()
    # Database uses one process-wide SQLite connection. Serialize the whole
    # limit check and reservation so concurrent requests cannot both admit the
    # last available call (or overlap BEGIN statements on that connection).
    with _admission_lock:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(l.daily_limit,?), COALESCE(u.calls,0) FROM users x "
            "LEFT JOIN ai_user_limits l ON l.user_id=x.id LEFT JOIN ai_daily_usage u "
            "ON u.user_id=x.id AND u.usage_date=? WHERE x.id=?",
            (DEFAULT_DAILY_LIMIT, day, user_id)).fetchone()
        if row and row[1] >= row[0]: return _deny(conn, user_id, day, "user_limit", LIMIT_MESSAGE)
        global_limit = _global_limit()
        if global_limit is None: return _deny(conn, user_id, day, "global_limit_unconfigured", GLOBAL_LIMIT_MESSAGE)
        used = conn.execute("SELECT COALESCE(SUM(u.calls),0) FROM ai_daily_usage u JOIN users x ON x.id=u.user_id "
                            "WHERE u.usage_date=? AND x.role<>'admin'", (day,)).fetchone()[0]
        if used >= global_limit: return _deny(conn, user_id, day, "global_limit", GLOBAL_LIMIT_MESSAGE)
        conn.execute("INSERT INTO ai_daily_usage(user_id,usage_date,calls) VALUES (?,?,1) "
                     "ON CONFLICT(user_id,usage_date) DO UPDATE SET calls=calls+1", (user_id, day))
        _db._commit()
    _admitted.set((user_id, day))

def _cost(provider, model, input_tokens, output_tokens):
    model, rates = (model or "").lower(), None
    if provider == "anthropic" and "sonnet" in model: rates = (3.0, 15.0)
    elif provider == "openai" and "gpt-4o-mini" in model: rates = (0.15, 0.60)
    return 0.0 if not rates else ((input_tokens or 0)*rates[0] + (output_tokens or 0)*rates[1])/1_000_000

def record(provider, model, input_tokens=None, output_tokens=None):
    conn, user_id = _conn(), get_current_user_id()
    if conn is None or not _metered_user(conn, user_id): return
    day = _today()
    reserved = _admitted.get() == (user_id, day)
    _admitted.set(None)
    conn.execute("INSERT INTO ai_daily_usage(user_id,usage_date,calls,input_tokens,output_tokens,estimated_cost_usd) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,usage_date) DO UPDATE SET calls=calls+excluded.calls,"
        "input_tokens=input_tokens+excluded.input_tokens,output_tokens=output_tokens+excluded.output_tokens," 
        "estimated_cost_usd=estimated_cost_usd+excluded.estimated_cost_usd",
        (user_id,day,0 if reserved else 1,input_tokens or 0,output_tokens or 0,
         _cost(provider,model,input_tokens,output_tokens)))
    _db._commit()
    provider_succeeded(provider)

def release():
    """Return a reserved request after a definite pre-billing rejection. Safe to call more than once."""
    conn, admitted = _conn(), _admitted.get()
    if conn is None or not admitted:
        return False
    _admitted.set(None)
    user_id, day = admitted
    with _admission_lock:
        conn.execute("UPDATE ai_daily_usage SET calls=MAX(0,calls-1) WHERE user_id=? AND usage_date=?",
                     (user_id, day))
        _db._commit()
    return True

def _error_values(exc):
    """Only non-sensitive provider error metadata used for classification; never stringify or log the response."""
    values = {str(getattr(exc, name, "") or "").lower() for name in ("code", "type")}
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            values.update(str(error.get(name, "") or "").lower() for name in ("code", "type", "message"))
    values.discard("")
    return values

def is_provider_credit_error(exc):
    """Recognize explicit exhausted-balance rejections, not throttling, auth, timeouts, or generic failures."""
    if getattr(exc, "status_code", None) == 402:
        return True
    values = _error_values(exc)
    exact = {"billing_error", "insufficient_quota", "credit_balance_too_low"}
    phrases = ("credit balance is too low", "insufficient credits", "insufficient prepaid balance")
    return bool(values & exact or any(phrase in value for value in values for phrase in phrases))

def _owner_alert(provider, key):
    try:
        conn = _conn()
        owner = conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
        if not owner:
            return
        from core.notify import routes as notify_routes
        notify_routes.store().post(
            owner[0], "studio", key, "AI provider credits need attention", url="/admin/members",
            body=f"{provider.title()} rejected a request because its prepaid balance is exhausted. "
                 "Review the provider billing account; Dieter will recover automatically after service returns.",
            kind="provider_credits", push=True, owner="curtis")
    except Exception as alert_error:
        print(f"Warning: provider-credit notification failed: {type(alert_error).__name__}")

def provider_rejected(provider, exc):
    """Turn an explicit balance rejection into one active incident and a friendly public error."""
    if not is_provider_credit_error(exc):
        raise exc
    release()
    conn, now = _conn(), time.time()
    key = f"provider-credits:{provider}:{time.time_ns()}"
    created = False
    if conn is not None:
        with _admission_lock:
            row = conn.execute("SELECT unavailable_since,alert_key FROM ai_provider_incidents WHERE provider=?",
                               (provider,)).fetchone()
            if not row or row[0] is None:
                conn.execute("INSERT INTO ai_provider_incidents(provider,unavailable_since,recovered_at,alert_key) "
                             "VALUES(?,?,NULL,?) ON CONFLICT(provider) DO UPDATE SET "
                             "unavailable_since=excluded.unavailable_since,recovered_at=NULL,alert_key=excluded.alert_key",
                             (provider, now, key))
                _db._commit()
                created = True
            else:
                key = row[1]
    if created:
        _owner_alert(provider, key)
    raise ProviderUnavailable(PROVIDER_UNAVAILABLE_MESSAGE) from exc

def provider_succeeded(provider):
    """A normal paid call is the recovery signal; no separate probe or extra spend."""
    conn = _conn()
    if conn is None:
        return False
    with _admission_lock:
        row = conn.execute("SELECT unavailable_since,alert_key FROM ai_provider_incidents WHERE provider=?",
                           (provider,)).fetchone()
        if not row or row[0] is None:
            return False
        conn.execute("UPDATE ai_provider_incidents SET unavailable_since=NULL,recovered_at=? WHERE provider=?",
                     (time.time(), provider))
        _db._commit()
    try:
        from core.notify import routes as notify_routes
        notify_routes.store().done(_admin_id(conn), row[1])
    except Exception as alert_error:
        print(f"Warning: provider-credit recovery update failed: {type(alert_error).__name__}")
    return True

def _admin_id(conn):
    row = conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
    return row[0] if row else None

def set_limit(user_id, daily_limit):
    conn, limit = _conn(), max(0, min(int(daily_limit), 1000))
    conn.execute("INSERT INTO ai_user_limits(user_id,daily_limit) VALUES (?,?) ON CONFLICT(user_id) "
                 "DO UPDATE SET daily_limit=excluded.daily_limit,updated_at=CURRENT_TIMESTAMP", (user_id,limit))
    _db._commit()

def admin_summary(days=14):
    conn = _conn()
    if conn is None: return {}
    rows = conn.execute("SELECT x.id user_id,COALESCE(l.daily_limit,?) daily_limit,u.usage_date," 
        "COALESCE(u.calls,0) calls,COALESCE(u.input_tokens,0) input_tokens,COALESCE(u.output_tokens,0) output_tokens," 
        "COALESCE(u.estimated_cost_usd,0) estimated_cost_usd FROM users x LEFT JOIN ai_user_limits l ON l.user_id=x.id " 
        "LEFT JOIN ai_daily_usage u ON u.user_id=x.id AND u.usage_date>=date('now',?) ORDER BY x.id,u.usage_date DESC",
        (DEFAULT_DAILY_LIMIT,f"-{max(1,int(days))-1} days")).fetchall()
    result = {}
    for raw in rows:
        item = dict(raw); uid = item.pop("user_id"); limit = item.pop("daily_limit")
        bucket = result.setdefault(uid,{"daily_limit":limit,"days":[]})
        if item["usage_date"]: bucket["days"].append(item)
    return result
