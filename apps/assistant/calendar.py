"""Encrypted Google Calendar connection for Assistant Scheduler."""
import hashlib, hmac, json, os, time, urllib.error, urllib.parse, urllib.request
from cryptography.fernet import Fernet, InvalidToken

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com/calendar/v3"
SCOPES = ("https://www.googleapis.com/auth/calendar.app.created",
          "https://www.googleapis.com/auth/calendar.events.readonly")
SCHEMA = """CREATE TABLE IF NOT EXISTS assistant_google_calendar_connections (
 user_id INTEGER PRIMARY KEY, encrypted_refresh_token TEXT NOT NULL, scopes TEXT NOT NULL,
 google_calendar_id TEXT NOT NULL, connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT DEFAULT CURRENT_TIMESTAMP, last_error_code TEXT DEFAULT '', last_error_at TEXT DEFAULT '')"""

class CalendarError(Exception): pass

def oauth_state(user_id, secret, now=None):
    stamp = int(now if now is not None else time.time()); payload = f"{int(user_id)}:{stamp}"
    return f"{payload}:{hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()}"

def check_oauth_state(state, user_id, secret, now=None, max_age=600):
    try: state_user, stamp, signature = state.split(":", 2); stamp = int(stamp)
    except (AttributeError, TypeError, ValueError): return False
    expected = oauth_state(int(state_user), secret, stamp).rsplit(":", 1)[1]
    age = int(now if now is not None else time.time()) - stamp
    return int(state_user) == int(user_id) and 0 <= age <= max_age and hmac.compare_digest(signature, expected)

class Store:
    def __init__(self, db, key=None):
        self.db, self.key, self._ready = db, key if key is not None else os.getenv("DIETER_GOOGLE_CALENDAR_KEY", ""), False
    def _conn(self):
        conn = self.db.connect()
        if not self._ready: conn.execute(SCHEMA); self.db._commit(); self._ready = True
        return conn
    def status(self, user_id):
        row = self._conn().execute("SELECT google_calendar_id, connected_at, last_error_code FROM assistant_google_calendar_connections WHERE user_id=?", (user_id,)).fetchone()
        if not row: return {"connected": False, "label": "Not connected", "needs_attention": False}
        return {"connected": True, "label": "Connected to Dieter", "needs_attention": bool(row["last_error_code"]), "calendar_id": row["google_calendar_id"]}
    def save(self, user_id, refresh_token, scopes, calendar_id):
        if not self.key: raise CalendarError("Calendar encryption is not configured.")
        encrypted = Fernet(self.key.encode()).encrypt(refresh_token.encode()).decode()
        self._conn().execute("INSERT INTO assistant_google_calendar_connections (user_id,encrypted_refresh_token,scopes,google_calendar_id) VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET encrypted_refresh_token=excluded.encrypted_refresh_token,scopes=excluded.scopes,google_calendar_id=excluded.google_calendar_id,updated_at=CURRENT_TIMESTAMP,last_error_code='',last_error_at=''", (user_id, encrypted, " ".join(scopes), calendar_id)); self.db._commit()
    def refresh_token(self, user_id):
        row = self._conn().execute("SELECT encrypted_refresh_token FROM assistant_google_calendar_connections WHERE user_id=?", (user_id,)).fetchone()
        if not row or not self.key: return ""
        try: return Fernet(self.key.encode()).decrypt(row["encrypted_refresh_token"].encode()).decode()
        except (InvalidToken, ValueError) as exc: raise CalendarError("The saved Calendar connection cannot be read.") from exc
    def disconnect(self, user_id):
        self._conn().execute("DELETE FROM assistant_google_calendar_connections WHERE user_id=?", (user_id,)); self.db._commit()

class GoogleClient:
    def _request(self, url, method="GET", form=None, token="", payload=None):
        headers, data = {"Accept": "application/json"}, None
        if form is not None: data=urllib.parse.urlencode(form).encode(); headers["Content-Type"]="application/x-www-form-urlencoded"
        elif payload is not None: data=json.dumps(payload).encode(); headers["Content-Type"]="application/json"
        if token: headers["Authorization"] = f"Bearer {token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers,method=method),timeout=20) as response: return json.loads(response.read().decode() or "{}")
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as exc: raise CalendarError("Google Calendar could not be reached. Try connecting again.") from exc
    def exchange(self, code, redirect_uri, client_id, client_secret):
        return self._request(TOKEN_URL,"POST",form={"code":code,"client_id":client_id,"client_secret":client_secret,"redirect_uri":redirect_uri,"grant_type":"authorization_code"})
    def create_calendar(self, access_token):
        return self._request(f"{API_URL}/calendars","POST",token=access_token,payload={"summary":"Dieter","timeZone":"America/Phoenix"})

def authorization_url(client_id, redirect_uri, state):
    return AUTH_URL+"?"+urllib.parse.urlencode({"client_id":client_id,"redirect_uri":redirect_uri,"response_type":"code","scope":" ".join(SCOPES),"access_type":"offline","prompt":"consent","include_granted_scopes":"true","state":state})
