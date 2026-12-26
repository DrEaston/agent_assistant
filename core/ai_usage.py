"""Per-person and global AI budgets, shared by every app's AI edge."""
import contextvars
import os
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from database import get_current_user_id

DEFAULT_DAILY_LIMIT = 40
DEFAULT_MONTHLY_LIMIT = 400
DEFAULT_BETA_BUDGET_USD = 25
DEFAULT_RESERVATION_MICRODOLLARS = 50_000
DEFAULT_DEEP_DAILY_LIMIT = 3
DEFAULT_DEEP_MONTHLY_LIMIT = 15
FEATURE_RESERVATION_MICRODOLLARS = {
    "voice_transcription": 10_000,
    "recipe_ocr": 30_000,
    "kitchen_ocr": 30_000,
    "kitchen_chat": 50_000,
    "trainer_chat": 50_000,
    "deep_chat": 200_000,
}
LIMIT_MESSAGE = "You've used today's AI requests. You can keep working manually until they reset tomorrow."
GLOBAL_LIMIT_MESSAGE = "Dieter's shared AI allowance is used for today. You can keep working manually until it resets."
DEEP_DAILY_LIMIT_MESSAGE = "You've used today's Deep turns. Everyday Ask Deeter is still available."
DEEP_MONTHLY_LIMIT_MESSAGE = "You've used this month's Deep turns. Everyday Ask Deeter is still available."
GLOBAL_LIMIT_ENV = "DIETER_NON_OWNER_AI_DAILY_LIMIT"
BETA_BUDGET_ENV = "DIETER_BETA_AI_MONTHLY_BUDGET_USD"
RESERVATION_ENV = "DIETER_BETA_AI_RESERVATION_USD"
DEEP_DAILY_LIMIT_ENV = "DIETER_DEEP_HELP_DAILY_LIMIT"
DEEP_MONTHLY_LIMIT_ENV = "DIETER_DEEP_HELP_MONTHLY_LIMIT"
OUTSIDE_OPENAI_KEY_ENV = "OUTSIDE_OPENAI_API_KEY"
OUTSIDE_ANTHROPIC_KEY_ENV = "OUTSIDE_ANTHROPIC_API_KEY"
PROVIDER_UNAVAILABLE_MESSAGE = ("AI assistance is temporarily unavailable. "
                                "You can still create, edit, and share manually.")
DIETER_TIME_ZONE = ZoneInfo("America/Phoenix")
_db = None
_admitted = contextvars.ContextVar("ai_usage_admitted", default=None)
_admission_lock = threading.RLock()
_ready_db = None

class DailyAILimitReached(RuntimeError): pass
class ProviderUnavailable(RuntimeError): pass

def configure(db):
    global _db, _ready_db
    _db = db
    _ready_db = None
    _admitted.set(None)

def _conn():
    global _ready_db
    if _db is None: return None
    conn = _db.connect()
    if _ready_db is conn:
        return conn
    with _admission_lock:
        if _ready_db is conn:
            return conn
        _initialize_schema(conn)
        _ready_db = conn
        return conn

def _initialize_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_daily_usage (
        user_id INTEGER NOT NULL, usage_date TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
        input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
        estimated_cost_usd REAL NOT NULL DEFAULT 0, PRIMARY KEY(user_id, usage_date),
        FOREIGN KEY(user_id) REFERENCES users(id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_user_limits (
        user_id INTEGER PRIMARY KEY, daily_limit INTEGER NOT NULL DEFAULT 20,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(user_id) REFERENCES users(id))""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_user_limits)").fetchall()}
    if "monthly_limit" not in columns:
        conn.execute("ALTER TABLE ai_user_limits ADD COLUMN monthly_limit INTEGER NOT NULL DEFAULT 50")
    if "enabled" not in columns:
        conn.execute("ALTER TABLE ai_user_limits ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_usage_reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, request_key TEXT UNIQUE,
        user_id INTEGER NOT NULL, usage_date TEXT NOT NULL, usage_month TEXT NOT NULL,
        reserved_microdollars INTEGER NOT NULL, settled_microdollars INTEGER,
        state TEXT NOT NULL DEFAULT 'reserved', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        settled_at TEXT, FOREIGN KEY(user_id) REFERENCES users(id))""")
    reservation_columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_usage_reservations)").fetchall()}
    if "feature_key" not in reservation_columns:
        conn.execute("ALTER TABLE ai_usage_reservations ADD COLUMN feature_key TEXT NOT NULL DEFAULT 'kitchen_ai'")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_usage_grants (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, period_kind TEXT NOT NULL,
        period_key TEXT NOT NULL, amount INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
        granted_by INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_daily_denials (
        usage_date TEXT NOT NULL, user_id INTEGER NOT NULL, reason TEXT NOT NULL,
        denied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    denial_columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_daily_denials)").fetchall()}
    if "feature_key" not in denial_columns:
        conn.execute("ALTER TABLE ai_daily_denials ADD COLUMN feature_key TEXT NOT NULL DEFAULT 'kitchen_ai'")
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_provider_incidents (
        provider TEXT PRIMARY KEY, unavailable_since REAL, recovered_at REAL, alert_key TEXT DEFAULT '')""")

def _today():
    return datetime.now(DIETER_TIME_ZONE).date().isoformat()

def _month(day=None):
    return (day or _today())[:7]

def _money_env(name, default):
    try:
        value = float((os.getenv(name) or str(default)).strip())
    except ValueError:
        return None
    return int(round(value * 1_000_000)) if value >= 0 else None

def _int_env(name, default, maximum=10_000):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 <= value <= maximum else None

def _reservation_microdollars(feature_key="kitchen_ai"):
    if (os.getenv(RESERVATION_ENV) or "").strip():
        return _money_env(RESERVATION_ENV, DEFAULT_RESERVATION_MICRODOLLARS / 1_000_000)
    return FEATURE_RESERVATION_MICRODOLLARS.get(feature_key, DEFAULT_RESERVATION_MICRODOLLARS)

def is_current_user_metered():
    conn, user_id = _conn(), get_current_user_id()
    return bool(conn is not None and _metered_user(conn, user_id))

def openai_api_key(fallback=""):
    """Return the outside-user capped OpenAI key for metered accounts when configured, else the shared key."""
    if is_current_user_metered():
        outside = (os.getenv(OUTSIDE_OPENAI_KEY_ENV) or "").strip()
        if outside:
            return outside
    return (os.getenv("OPENAI_API_KEY") or fallback or "").strip()

def anthropic_api_key(fallback=""):
    """Return the outside-user capped Anthropic key for metered accounts when configured, else the shared key."""
    if is_current_user_metered():
        outside = (os.getenv(OUTSIDE_ANTHROPIC_KEY_ENV) or "").strip().lstrip("\ufeff").strip()
        if outside:
            return outside
    return (os.getenv("ANTHROPIC_API_KEY") or fallback or "").strip().lstrip("\ufeff").strip()

def _global_limit():
    raw = (os.getenv(GLOBAL_LIMIT_ENV) or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 <= value <= 1_000_000 else None

def _deny(conn, user_id, day, reason, message, feature_key="kitchen_ai"):
    conn.execute("INSERT INTO ai_daily_denials(usage_date,user_id,reason,feature_key) VALUES (?,?,?,?)",
                 (day, user_id, reason, feature_key))
    _db._commit()
    if reason in {"user_limit", "monthly_limit", "global_limit", "budget_limit"}:
        _quota_alert(conn, user_id, day, reason)
    raise DailyAILimitReached(message)

def _quota_alert(conn, user_id, day, reason):
    """Post one owner-only, content-free alert for this person's exhausted quota window."""
    period = day if reason in {"user_limit", "global_limit"} else _month(day)
    key = f"beta-ai-quota:{user_id}:{reason}:{period}"
    owner = _admin_id(conn)
    if not owner:
        return
    status_now = status(user_id)
    window = status_now["monthly" if reason in {"monthly_limit", "budget_limit"} else "daily"]
    if reason in {"monthly_limit", "budget_limit"}:
        feature_where, feature_period = "usage_month=?", _month(day)
    else:
        feature_where, feature_period = "usage_date=?", day
    features = conn.execute(
        "SELECT feature_key,COUNT(*) total FROM ai_usage_reservations "
        f"WHERE user_id=? AND {feature_where} AND state<>'released' GROUP BY feature_key ORDER BY feature_key",
        (user_id, feature_period)).fetchall()
    feature_text = ", ".join(f"{row[0]}: {row[1]}" for row in features) or "none recorded"
    cost = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(settled_microdollars,reserved_microdollars)),0) "
        "FROM ai_usage_reservations WHERE user_id=? AND usage_month=? AND state<>'released'",
        (user_id, _month(day))).fetchone()[0] / 1_000_000
    label = {"user_limit": "daily", "monthly_limit": "monthly", "global_limit": "shared daily",
             "budget_limit": "shared monthly budget"}[reason]
    body = (f"A Kitchen beta member reached the {label} AI limit. "
            f"Used {window['used']} of {window['limit'] + window['granted']} requests; "
            f"estimated monthly cost ${cost:.2f}; features: {feature_text}; resets {window['reset_at']}.")
    try:
        from core.notify import routes as notify_routes
        notify_store = notify_routes.store()
        if notify_store is None or getattr(notify_store, "db", None) is not _db:
            from core.notify.store import NotifyStore
            notify_store = NotifyStore(_db)
        notify_store.post(owner, "kitchen", key, "Kitchen AI allowance reached", body=body,
                          url=f"/admin/members?member={user_id}", kind="beta_ai_quota", push=True, owner="curtis")
    except Exception as alert_error:
        print(f"Warning: beta-AI quota notification failed: {type(alert_error).__name__}")

def _metered_user(conn, user_id):
    if not user_id: return False
    user = conn.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    if not user or user["role"] == "admin": return False
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_memberships'").fetchone()
    return bool(exists and conn.execute(
        "SELECT 1 FROM app_memberships WHERE user_id=? AND app IN ('kitchen', 'trainer') AND status='active'",
        (user_id,),
    ).fetchone())

def _granted(conn, user_id, kind, key):
    return conn.execute(
        "SELECT COALESCE(SUM(amount),0) FROM ai_usage_grants WHERE user_id=? AND period_kind=? AND period_key=?",
        (user_id, kind, key)).fetchone()[0]

def _policy(conn, user_id):
    row = conn.execute(
        "SELECT COALESCE(l.daily_limit,?),COALESCE(l.monthly_limit,?),COALESCE(l.enabled,1) "
        "FROM users x LEFT JOIN ai_user_limits l ON l.user_id=x.id WHERE x.id=?",
        (DEFAULT_DAILY_LIMIT, DEFAULT_MONTHLY_LIMIT, user_id)).fetchone()
    return tuple(row) if row else (DEFAULT_DAILY_LIMIT, DEFAULT_MONTHLY_LIMIT, 1)

def check(idempotency_key=None, feature_key="kitchen_ai"):
    conn, user_id = _conn(), get_current_user_id()
    if conn is None: return
    day, month = _today(), _month()
    # Database uses one process-wide SQLite connection. Serialize the whole
    # limit check and reservation so concurrent requests cannot both admit the
    # last available call (or overlap BEGIN statements on that connection).
    with _admission_lock:
        if not _metered_user(conn, user_id): return
        conn.execute("BEGIN IMMEDIATE")
        if idempotency_key:
            prior = conn.execute("SELECT id,state FROM ai_usage_reservations WHERE request_key=?",
                                 (idempotency_key,)).fetchone()
            if prior:
                _db._commit()
                _admitted.set(prior[0] if prior[1] == "reserved" else None)
                return
        daily_limit, monthly_limit, enabled = _policy(conn, user_id)
        if not enabled:
            return _deny(conn, user_id, day, "disabled", "AI assistance is not enabled for this Kitchen account.", feature_key)
        daily_used = conn.execute("SELECT COALESCE(calls,0) FROM ai_daily_usage WHERE user_id=? AND usage_date=?",
                                  (user_id, day)).fetchone()
        daily_used = daily_used[0] if daily_used else 0
        if daily_used >= daily_limit + _granted(conn, user_id, "day", day):
            return _deny(conn, user_id, day, "user_limit", LIMIT_MESSAGE, feature_key)
        monthly_used = conn.execute(
            "SELECT COALESCE(SUM(calls),0) FROM ai_daily_usage WHERE user_id=? AND substr(usage_date,1,7)=?",
            (user_id, month)).fetchone()[0]
        if monthly_used >= monthly_limit + _granted(conn, user_id, "month", month):
            return _deny(conn, user_id, day, "monthly_limit", "You've used this month's AI requests. You can keep working manually until they reset.", feature_key)
        if feature_key == "deep_chat":
            deep_daily_limit = _int_env(DEEP_DAILY_LIMIT_ENV, DEFAULT_DEEP_DAILY_LIMIT)
            deep_monthly_limit = _int_env(DEEP_MONTHLY_LIMIT_ENV, DEFAULT_DEEP_MONTHLY_LIMIT)
            if deep_daily_limit is None or deep_monthly_limit is None:
                return _deny(conn, user_id, day, "deep_unconfigured", DEEP_DAILY_LIMIT_MESSAGE, feature_key)
            deep_daily_used = conn.execute(
                "SELECT COUNT(*) FROM ai_usage_reservations "
                "WHERE user_id=? AND usage_date=? AND feature_key='deep_chat' AND state<>'released'",
                (user_id, day)).fetchone()[0]
            if deep_daily_used >= deep_daily_limit:
                return _deny(conn, user_id, day, "deep_daily_limit", DEEP_DAILY_LIMIT_MESSAGE, feature_key)
            deep_monthly_used = conn.execute(
                "SELECT COUNT(*) FROM ai_usage_reservations "
                "WHERE user_id=? AND usage_month=? AND feature_key='deep_chat' AND state<>'released'",
                (user_id, month)).fetchone()[0]
            if deep_monthly_used >= deep_monthly_limit:
                return _deny(conn, user_id, day, "deep_monthly_limit", DEEP_MONTHLY_LIMIT_MESSAGE, feature_key)
        global_limit = _global_limit()
        if global_limit is None: return _deny(conn, user_id, day, "global_limit_unconfigured", GLOBAL_LIMIT_MESSAGE, feature_key)
        used = conn.execute("SELECT COALESCE(SUM(u.calls),0) FROM ai_daily_usage u JOIN users x ON x.id=u.user_id "
                            "WHERE u.usage_date=? AND x.role<>'admin'", (day,)).fetchone()[0]
        if used >= global_limit: return _deny(conn, user_id, day, "global_limit", GLOBAL_LIMIT_MESSAGE, feature_key)
        budget = _money_env(BETA_BUDGET_ENV, DEFAULT_BETA_BUDGET_USD)
        reserve = _reservation_microdollars(feature_key)
        if budget is None or reserve is None:
            return _deny(conn, user_id, day, "budget_unconfigured", GLOBAL_LIMIT_MESSAGE, feature_key)
        spent = conn.execute(
            "SELECT COALESCE(SUM(COALESCE(settled_microdollars,reserved_microdollars)),0) "
            "FROM ai_usage_reservations WHERE usage_month=? AND state<>'released'", (month,)).fetchone()[0]
        if spent + reserve > budget:
            return _deny(conn, user_id, day, "budget_limit", "The shared beta AI budget is used for this month. You can keep working manually.", feature_key)
        conn.execute("INSERT INTO ai_daily_usage(user_id,usage_date,calls) VALUES (?,?,1) "
                     "ON CONFLICT(user_id,usage_date) DO UPDATE SET calls=calls+1", (user_id, day))
        cursor = conn.execute(
            "INSERT INTO ai_usage_reservations(request_key,user_id,usage_date,usage_month,reserved_microdollars,feature_key) "
            "VALUES (?,?,?,?,?,?)", (idempotency_key, user_id, day, month, reserve, str(feature_key or "kitchen_ai")[:40]))
        _db._commit()
    _admitted.set(cursor.lastrowid)

def _cost(provider, model, input_tokens, output_tokens):
    model_low = (model or "").lower()
    if input_tokens is None and output_tokens is None:
        # Known OpenAI audio transcription models use duration-based pricing (~$0.003/min
        # for gpt-4o-mini-transcribe; $0.006/min for whisper-1). Settle a conservative
        # per-clip estimate instead of burning the full reservation, while unknown audio
        # models still return None and keep the full reservation.
        if provider == "openai":
            if "gpt-4o-mini-transcribe" in model_low:
                return 0.003
            if "gpt-4o-transcribe" in model_low or "whisper" in model_low:
                return 0.006
        return None
    rates = None
    if provider == "anthropic":
        if "haiku-5" in model_low:
            rates = (0.10, 0.50)
        elif "haiku" in model_low:
            rates = (1.00, 5.00)
        elif "opus" in model_low:
            rates = (15.0, 75.0)
        elif "sonnet" in model_low:
            rates = (3.0, 15.0)
    elif provider == "openai":
        if "gpt-6-luna" in model_low:
            rates = (0.05, 0.25)
        elif "gpt-5.4-mini" in model_low:
            rates = (0.75, 4.50)
        elif "gpt-5-mini" in model_low:
            rates = (0.25, 2.00)
        elif "gpt-5.4" in model_low or "gpt-5" in model_low:
            rates = (2.50, 15.00)
        elif "gpt-4o-mini" in model_low:
            rates = (0.15, 0.60)
        elif "gpt-4o" in model_low:
            rates = (2.50, 10.00)
    return None if not rates else ((input_tokens or 0)*rates[0] + (output_tokens or 0)*rates[1])/1_000_000

def record(provider, model, input_tokens=None, output_tokens=None, *, count_call=True):
    conn, user_id = _conn(), get_current_user_id()
    if conn is None or not _metered_user(conn, user_id): return
    day = _today()
    reservation_id = _admitted.get()
    reserved = reservation_id is not None
    _admitted.set(None)
    cost = _cost(provider,model,input_tokens,output_tokens)
    # Unknown pricing (including audio models) stays at the conservative pre-call
    # reservation. Settling it to zero would turn a successful paid call into a
    # budget bypass merely because its pricing is not token based or not listed.
    settled_microdollars = None
    if reservation_id:
        reserved_row = conn.execute(
            "SELECT reserved_microdollars FROM ai_usage_reservations WHERE id=? AND user_id=?",
            (reservation_id, user_id)).fetchone()
        settled_microdollars = round(cost * 1_000_000) if cost is not None else reserved_row[0]
    conn.execute("INSERT INTO ai_daily_usage(user_id,usage_date,calls,input_tokens,output_tokens,estimated_cost_usd) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,usage_date) DO UPDATE SET calls=calls+excluded.calls,"
        "input_tokens=input_tokens+excluded.input_tokens,output_tokens=output_tokens+excluded.output_tokens," 
        "estimated_cost_usd=estimated_cost_usd+excluded.estimated_cost_usd",
        (user_id,day,0 if (reserved or not count_call) else 1,input_tokens or 0,output_tokens or 0,
         cost or 0))
    if reservation_id:
        conn.execute("UPDATE ai_usage_reservations SET settled_microdollars=?,state='settled',settled_at=CURRENT_TIMESTAMP "
                     "WHERE id=? AND user_id=? AND state='reserved'", (settled_microdollars, reservation_id, user_id))
    _db._commit()
    provider_succeeded(provider)

def release():
    """Return a reserved request after a definite pre-billing rejection. Safe to call more than once."""
    conn, admitted = _conn(), _admitted.get()
    if conn is None or not admitted:
        return False
    _admitted.set(None)
    with _admission_lock:
        row = conn.execute("SELECT user_id,usage_date,state FROM ai_usage_reservations WHERE id=?", (admitted,)).fetchone()
        if not row or row[2] != "reserved":
            return False
        conn.execute("UPDATE ai_usage_reservations SET state='released',settled_at=CURRENT_TIMESTAMP WHERE id=?", (admitted,))
        conn.execute("UPDATE ai_daily_usage SET calls=MAX(0,calls-1) WHERE user_id=? AND usage_date=?",
                     (row[0], row[1]))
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

def set_limit(user_id, daily_limit, monthly_limit=None, enabled=None):
    conn, limit = _conn(), max(0, min(int(daily_limit), 1000))
    current = _policy(conn, user_id)
    monthly = current[1] if monthly_limit is None else max(0, min(int(monthly_limit), 10000))
    active = current[2] if enabled is None else int(bool(enabled))
    conn.execute("INSERT INTO ai_user_limits(user_id,daily_limit) VALUES (?,?) ON CONFLICT(user_id) "
                 "DO UPDATE SET daily_limit=excluded.daily_limit,monthly_limit=?,enabled=?,updated_at=CURRENT_TIMESTAMP",
                 (user_id,limit,monthly,active))
    conn.execute("UPDATE ai_user_limits SET monthly_limit=?,enabled=? WHERE user_id=?", (monthly,active,user_id))
    _db._commit()

def grant(user_id, period_kind, amount, idempotency_key, granted_by=None, period_key=None):
    """Add temporary requests to one current quota window; retries return the original grant."""
    if period_kind not in ("day", "month"):
        raise ValueError("period_kind must be day or month")
    amount = max(1, min(int(amount), 1000))
    key = period_key or (_today() if period_kind == "day" else _month())
    conn = _conn()
    with _admission_lock:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT amount FROM ai_usage_grants WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if existing:
            _db._commit()
            return existing[0]
        conn.execute("INSERT INTO ai_usage_grants(user_id,period_kind,period_key,amount,idempotency_key,granted_by) "
                     "VALUES (?,?,?,?,?,?)", (user_id,period_kind,key,amount,idempotency_key,granted_by))
        _db._commit()
    return amount

def grant_and_notify(user_id, period_kind, amount, idempotency_key, granted_by):
    """Grant a current-window allowance and send one neutral, retry-safe recipient notice."""
    granted = grant(user_id, period_kind, amount, idempotency_key, granted_by)
    current = status(user_id)
    if not current:
        raise ValueError("Temporary AI credits are only available to active Kitchen beta members")
    window = current["daily" if period_kind == "day" else "monthly"]
    from core.notify import routes as notify_routes
    notify_store = notify_routes.store()
    if notify_store is None or getattr(notify_store, "db", None) is not _db:
        from core.notify.store import NotifyStore
        notify_store = NotifyStore(_db)
    notify_store.post(
        user_id, "kitchen", f"beta-ai-grant:{idempotency_key}",
        "Your AI credits have been refreshed",
        body=(f"{granted} additional AI credits are available. "
              f"You have {window['remaining']} remaining; they reset {window['reset_at']}."),
        url="/apps/recipes", kind="beta_ai_grant", push=True,
    )
    return {"amount": granted, "remaining": window["remaining"], "reset_at": window["reset_at"]}

def grant_history(user_id, limit=10):
    """Return the private audit trail used on Members; grantor identity never reaches recipients."""
    conn = _conn()
    if conn is None:
        return []
    return [dict(row) for row in conn.execute(
        "SELECT g.period_kind,g.period_key,g.amount,g.created_at,u.display_name granted_by_name "
        "FROM ai_usage_grants g LEFT JOIN users u ON u.id=g.granted_by "
        "WHERE g.user_id=? ORDER BY g.id DESC LIMIT ?", (user_id, max(1, min(int(limit), 50)))
    ).fetchall()]

def status(user_id=None):
    conn, user_id = _conn(), user_id or get_current_user_id()
    if conn is None or not user_id or not _metered_user(conn, user_id):
        return {}
    day, month = _today(), _month()
    daily_limit, monthly_limit, enabled = _policy(conn, user_id)
    daily_used = conn.execute("SELECT COALESCE(calls,0) FROM ai_daily_usage WHERE user_id=? AND usage_date=?",
                              (user_id,day)).fetchone()
    daily_used = daily_used[0] if daily_used else 0
    monthly_used = conn.execute("SELECT COALESCE(SUM(calls),0) FROM ai_daily_usage WHERE user_id=? AND substr(usage_date,1,7)=?",
                                (user_id,month)).fetchone()[0]
    dg, mg = _granted(conn,user_id,"day",day), _granted(conn,user_id,"month",month)
    now = datetime.now(DIETER_TIME_ZONE)
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), DIETER_TIME_ZONE)
    if now.month == 12:
        next_month = datetime(now.year + 1, 1, 1, tzinfo=DIETER_TIME_ZONE)
    else:
        next_month = datetime(now.year, now.month + 1, 1, tzinfo=DIETER_TIME_ZONE)
    budget = _money_env(BETA_BUDGET_ENV, DEFAULT_BETA_BUDGET_USD)
    reserve = _reservation_microdollars("kitchen_ai")
    spent = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(settled_microdollars,reserved_microdollars)),0) "
        "FROM ai_usage_reservations WHERE usage_month=? AND state<>'released'", (month,)).fetchone()[0]
    global_limit = _global_limit()
    global_used = conn.execute(
        "SELECT COALESCE(SUM(u.calls),0) FROM ai_daily_usage u JOIN users x ON x.id=u.user_id "
        "WHERE u.usage_date=? AND x.role<>'admin'", (day,)).fetchone()[0]
    shared_available = (budget is not None and reserve is not None and spent + reserve <= budget
                        and global_limit is not None and global_used < global_limit)
    daily_remaining = max(0, daily_limit + dg - daily_used)
    monthly_remaining = max(0, monthly_limit + mg - monthly_used)
    deep_daily_limit = _int_env(DEEP_DAILY_LIMIT_ENV, DEFAULT_DEEP_DAILY_LIMIT) or 0
    deep_monthly_limit = _int_env(DEEP_MONTHLY_LIMIT_ENV, DEFAULT_DEEP_MONTHLY_LIMIT) or 0
    deep_daily_used = conn.execute(
        "SELECT COUNT(*) FROM ai_usage_reservations "
        "WHERE user_id=? AND usage_date=? AND feature_key='deep_chat' AND state<>'released'",
        (user_id, day)).fetchone()[0]
    deep_monthly_used = conn.execute(
        "SELECT COUNT(*) FROM ai_usage_reservations "
        "WHERE user_id=? AND usage_month=? AND feature_key='deep_chat' AND state<>'released'",
        (user_id, month)).fetchone()[0]
    binding = ("disabled" if not enabled else "daily" if not daily_remaining else
               "monthly" if not monthly_remaining else "shared" if not shared_available else None)
    return {"enabled":bool(enabled), "binding":binding,
            "daily":{"used":daily_used,"limit":daily_limit,"granted":dg,
            "remaining":daily_remaining,"reset_at":tomorrow.isoformat()},
            "monthly":{"used":monthly_used,"limit":monthly_limit,"granted":mg,
            "remaining":monthly_remaining,"reset_at":next_month.isoformat()},
            "deep":{"used_today":deep_daily_used,"daily_limit":deep_daily_limit,
            "daily_remaining":max(0, deep_daily_limit - deep_daily_used),
            "used_month":deep_monthly_used,"monthly_limit":deep_monthly_limit,
            "monthly_remaining":max(0, deep_monthly_limit - deep_monthly_used)},
            "shared":{"available":shared_available,"reset_at":next_month.isoformat()}}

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
