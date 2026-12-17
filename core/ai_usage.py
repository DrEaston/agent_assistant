"""Per-person AI budgets and daily usage, shared by every app's AI edge."""
from datetime import date
from database import get_current_user_id

DEFAULT_DAILY_LIMIT = 20
LIMIT_MESSAGE = "You've used today's AI requests. Dieter will be ready for you again tomorrow."
_db = None

class DailyAILimitReached(RuntimeError): pass

def configure(db):
    global _db
    _db = db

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
    return conn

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
    row = conn.execute(
        "SELECT COALESCE(l.daily_limit,?), COALESCE(u.calls,0) FROM users x "
        "LEFT JOIN ai_user_limits l ON l.user_id=x.id LEFT JOIN ai_daily_usage u "
        "ON u.user_id=x.id AND u.usage_date=? WHERE x.id=?",
        (DEFAULT_DAILY_LIMIT, date.today().isoformat(), user_id)).fetchone()
    if row and row[1] >= row[0]: raise DailyAILimitReached(LIMIT_MESSAGE)

def _cost(provider, model, input_tokens, output_tokens):
    model, rates = (model or "").lower(), None
    if provider == "anthropic" and "sonnet" in model: rates = (3.0, 15.0)
    elif provider == "openai" and "gpt-4o-mini" in model: rates = (0.15, 0.60)
    return 0.0 if not rates else ((input_tokens or 0)*rates[0] + (output_tokens or 0)*rates[1])/1_000_000

def record(provider, model, input_tokens=None, output_tokens=None):
    conn, user_id = _conn(), get_current_user_id()
    if conn is None or not _metered_user(conn, user_id): return
    conn.execute("INSERT INTO ai_daily_usage(user_id,usage_date,calls,input_tokens,output_tokens,estimated_cost_usd) "
        "VALUES (?,?,1,?,?,?) ON CONFLICT(user_id,usage_date) DO UPDATE SET calls=calls+1," 
        "input_tokens=input_tokens+excluded.input_tokens,output_tokens=output_tokens+excluded.output_tokens," 
        "estimated_cost_usd=estimated_cost_usd+excluded.estimated_cost_usd",
        (user_id,date.today().isoformat(),input_tokens or 0,output_tokens or 0,
         _cost(provider,model,input_tokens,output_tokens)))
    _db._commit()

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
