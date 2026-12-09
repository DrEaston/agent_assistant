"""Encrypted Google Calendar connection for Assistant Scheduler."""
import hashlib, hmac, json, os, time, urllib.error, urllib.parse, urllib.request
from datetime import date, datetime, time as clock_time, timedelta
from zoneinfo import ZoneInfo
from cryptography.fernet import Fernet, InvalidToken

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com/calendar/v3"
SCOPES = ("https://www.googleapis.com/auth/calendar.app.created",
          "https://www.googleapis.com/auth/calendar.events.readonly")
SCHEMA = """CREATE TABLE IF NOT EXISTS assistant_google_calendar_connections (
 user_id INTEGER PRIMARY KEY, encrypted_refresh_token TEXT NOT NULL, scopes TEXT NOT NULL,
 google_calendar_id TEXT NOT NULL, connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT DEFAULT CURRENT_TIMESTAMP, last_error_code TEXT DEFAULT '', last_error_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS assistant_google_calendar_events (
 scheduler_item_id INTEGER NOT NULL, user_id INTEGER NOT NULL, calendar_id TEXT NOT NULL,
 google_event_id TEXT DEFAULT '', sync_status TEXT NOT NULL DEFAULT 'pending',
 last_synced_version TEXT DEFAULT '', last_synced_at TEXT DEFAULT '',
 PRIMARY KEY (scheduler_item_id, user_id))"""

class CalendarError(Exception): pass

class CalendarHTTPError(CalendarError):
    def __init__(self, status):
        super().__init__("Google Calendar could not be reached. Try connecting again.")
        self.status = status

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
        if not self._ready: conn.executescript(SCHEMA); self.db._commit(); self._ready = True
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
    def connection(self, user_id):
        return self._conn().execute("SELECT google_calendar_id FROM assistant_google_calendar_connections WHERE user_id=?", (user_id,)).fetchone()
    def mapping(self, item_id, user_id):
        return self._conn().execute("SELECT * FROM assistant_google_calendar_events WHERE scheduler_item_id=? AND user_id=?", (item_id, user_id)).fetchone()
    def pending(self, item_id, user_id, calendar_id, event_id=""):
        self._conn().execute("INSERT INTO assistant_google_calendar_events (scheduler_item_id,user_id,calendar_id,google_event_id,sync_status) VALUES (?,?,?,?, 'pending') ON CONFLICT(scheduler_item_id,user_id) DO UPDATE SET calendar_id=excluded.calendar_id,google_event_id=CASE WHEN excluded.google_event_id='' THEN assistant_google_calendar_events.google_event_id ELSE excluded.google_event_id END,sync_status='pending'", (item_id,user_id,calendar_id,event_id)); self.db._commit()
    def synced(self, item_id, user_id, calendar_id, event_id, version=""):
        self._conn().execute("INSERT INTO assistant_google_calendar_events (scheduler_item_id,user_id,calendar_id,google_event_id,sync_status,last_synced_version,last_synced_at) VALUES (?,?,?,?, 'synced',?,CURRENT_TIMESTAMP) ON CONFLICT(scheduler_item_id,user_id) DO UPDATE SET calendar_id=excluded.calendar_id,google_event_id=excluded.google_event_id,sync_status='synced',last_synced_version=excluded.last_synced_version,last_synced_at=CURRENT_TIMESTAMP", (item_id,user_id,calendar_id,event_id,version)); self.db._commit()
    def remove_mapping(self, item_id, user_id):
        self._conn().execute("DELETE FROM assistant_google_calendar_events WHERE scheduler_item_id=? AND user_id=?", (item_id,user_id)); self.db._commit()
    def error(self, user_id, code):
        self._conn().execute("UPDATE assistant_google_calendar_connections SET last_error_code=?,last_error_at=CURRENT_TIMESTAMP WHERE user_id=?", (code,user_id)); self.db._commit()

class GoogleClient:
    def _request(self, url, method="GET", form=None, token="", payload=None):
        headers, data = {"Accept": "application/json"}, None
        if form is not None: data=urllib.parse.urlencode(form).encode(); headers["Content-Type"]="application/x-www-form-urlencoded"
        elif payload is not None: data=json.dumps(payload).encode(); headers["Content-Type"]="application/json"
        if token: headers["Authorization"] = f"Bearer {token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers,method=method),timeout=20) as response: return json.loads(response.read().decode() or "{}")
        except urllib.error.HTTPError as exc: raise CalendarHTTPError(exc.code) from exc
        except (urllib.error.URLError, ValueError) as exc: raise CalendarError("Google Calendar could not be reached. Try connecting again.") from exc
    def exchange(self, code, redirect_uri, client_id, client_secret):
        return self._request(TOKEN_URL,"POST",form={"code":code,"client_id":client_id,"client_secret":client_secret,"redirect_uri":redirect_uri,"grant_type":"authorization_code"})
    def create_calendar(self, access_token):
        return self._request(f"{API_URL}/calendars","POST",token=access_token,payload={"summary":"Dieter","timeZone":"America/Phoenix"})
    def refresh(self, refresh_token, client_id, client_secret):
        return self._request(TOKEN_URL,"POST",form={"refresh_token":refresh_token,"client_id":client_id,"client_secret":client_secret,"grant_type":"refresh_token"})
    def create_event(self, calendar_id, token, payload):
        return self._request(f"{API_URL}/calendars/{urllib.parse.quote(calendar_id, safe='')}/events", "POST", token=token, payload=payload)
    def get_event(self, calendar_id, event_id, token):
        return self._request(f"{API_URL}/calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}", token=token)
    def update_event(self, calendar_id, event_id, token, payload):
        return self._request(f"{API_URL}/calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}", "PUT", token=token, payload=payload)
    def delete_event(self, calendar_id, event_id, token):
        return self._request(f"{API_URL}/calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}", "DELETE", token=token)
    def calendar_list(self, token, page_token=""):
        query = {"maxResults": 250}
        if page_token: query["pageToken"] = page_token
        return self._request(f"{API_URL}/users/me/calendarList?{urllib.parse.urlencode(query)}", token=token)
    def events(self, calendar_id, token, time_min, time_max, page_token=""):
        query = {"timeMin": time_min, "timeMax": time_max, "singleEvents": "true", "maxResults": 2500}
        if page_token: query["pageToken"] = page_token
        return self._request(f"{API_URL}/calendars/{urllib.parse.quote(calendar_id, safe='')}/events?{urllib.parse.urlencode(query)}", token=token)

MARKER_VERSION = "1"

class Sync:
    """Best-effort write-through sync; Scheduler remains the source of truth."""
    def __init__(self, db, client=None, key=None, client_id=None, client_secret=None):
        self.store = Store(db, key=key)
        self.client = client or GoogleClient()
        self.client_id = client_id if client_id is not None else os.getenv("DIETER_GOOGLE_CALENDAR_CLIENT_ID", "")
        self.client_secret = client_secret if client_secret is not None else os.getenv("DIETER_GOOGLE_CALENDAR_CLIENT_SECRET", "")
    def _token(self, user_id):
        result = self.client.refresh(self.store.refresh_token(user_id), self.client_id, self.client_secret)
        if not result.get("access_token"): raise CalendarError("Google Calendar needs to be connected again.")
        return result["access_token"]
    @staticmethod
    def _payload(item):
        item_id = str(item["id"])
        return {"summary": item["title"], "description": item.get("notes", ""),
                "start":{"dateTime":item["starts_at"],"timeZone":item.get("time_zone") or "America/Phoenix"},
                "end":{"dateTime":item["ends_at"],"timeZone":item.get("time_zone") or "America/Phoenix"},
                "extendedProperties":{"private":{"dieter_scheduler_id":item_id,"dieter_schema_version":MARKER_VERSION}}}
    @staticmethod
    def _event_id(user_id, item_id):
        return hashlib.sha256(f"dieter:{user_id}:{item_id}".encode()).hexdigest()[:32]
    def _create(self, calendar_id, token, item, user_id):
        payload = self._payload(item)
        payload["id"] = self._event_id(user_id, item["id"])
        try:
            return self.client.create_event(calendar_id, token, payload)
        except CalendarHTTPError as exc:
            if exc.status != 409: raise
            existing = self.client.get_event(calendar_id, payload["id"], token)
            if not self._ours(existing, item["id"]): raise CalendarError("The Calendar event ID is already in use.")
            return existing
    @staticmethod
    def _ours(event, item_id):
        private = event.get("extendedProperties", {}).get("private", {})
        return private.get("dieter_scheduler_id") == str(item_id) and private.get("dieter_schema_version") == MARKER_VERSION
    def sync(self, item, user_id):
        connection = self.store.connection(user_id)
        if not connection: return False
        calendar_id, mapping = connection["google_calendar_id"], self.store.mapping(item["id"], user_id)
        if item.get("status") != "open" or not item.get("starts_at") or not item.get("ends_at"):
            return self.delete(item["id"], user_id)
        self.store.pending(item["id"], user_id, calendar_id, mapping["google_event_id"] if mapping else "")
        try:
            token = self._token(user_id)
            if mapping and mapping["google_event_id"]:
                try: existing = self.client.get_event(calendar_id, mapping["google_event_id"], token)
                except CalendarHTTPError as exc:
                    if exc.status != 404: raise
                    self.store.remove_mapping(item["id"], user_id); mapping = None
                if mapping:
                    if not self._ours(existing, item["id"]):
                        self.store.error(user_id, "event_detached"); return False
                    event = self.client.update_event(calendar_id, mapping["google_event_id"], token, self._payload(item))
                else: event = self._create(calendar_id, token, item, user_id)
            else: event = self._create(calendar_id, token, item, user_id)
            self.store.synced(item["id"], user_id, calendar_id, event["id"], event.get("etag", "")); return True
        except CalendarHTTPError as exc:
            if exc.status in (401, 403): self.store.error(user_id, "authorization")
            return False
        except CalendarError: return False
    def delete(self, item_id, user_id):
        mapping = self.store.mapping(item_id, user_id)
        if not mapping: return True
        self.store.pending(item_id, user_id, mapping["calendar_id"], mapping["google_event_id"])
        try:
            token = self._token(user_id)
            try: existing = self.client.get_event(mapping["calendar_id"], mapping["google_event_id"], token)
            except CalendarHTTPError as exc:
                if exc.status == 404: self.store.remove_mapping(item_id, user_id); return True
                raise
            if not self._ours(existing, item_id): self.store.error(user_id, "event_detached"); return False
            self.client.delete_event(mapping["calendar_id"], mapping["google_event_id"], token)
            self.store.remove_mapping(item_id, user_id); return True
        except CalendarHTTPError as exc:
            if exc.status in (401, 403): self.store.error(user_id, "authorization")
            return False
        except CalendarError: return False

    def conflicts(self, starts_at, ends_at, user_id):
        """Return reduced busy intervals only; never retain private event details."""
        connection = self.store.connection(user_id)
        if not connection: return []
        start, end = datetime.fromisoformat(starts_at), datetime.fromisoformat(ends_at)
        if end <= start or end - start > timedelta(days=31):
            raise CalendarError("Choose a planning window of 31 days or less.")
        try:
            token = self._token(user_id)
            calendars, page = [], ""
            while True:
                result = self.client.calendar_list(token, page)
                calendars.extend(c.get("id", "") for c in result.get("items", [])
                                 if c.get("id") and not c.get("deleted") and c.get("id") != connection["google_calendar_id"])
                page = result.get("nextPageToken", "")
                if not page: break
            busy = []
            for calendar_id in calendars:
                page = ""
                while True:
                    result = self.client.events(calendar_id, token, start.isoformat(), end.isoformat(), page)
                    for event in result.get("items", []):
                        interval = _busy_interval(event)
                        if interval and interval[0] < end and interval[1] > start:
                            busy.append({"start": interval[0].isoformat(), "end": interval[1].isoformat()})
                    page = result.get("nextPageToken", "")
                    if not page: break
            return busy
        except CalendarHTTPError as exc:
            if exc.status in (401, 403): self.store.error(user_id, "authorization")
            return []
        except CalendarError:
            return []


def _busy_interval(event):
    """Reduce a Google event to its interval without returning its private fields."""
    if event.get("status") == "cancelled" or event.get("transparency") == "transparent": return None
    start, end = event.get("start", {}), event.get("end", {})
    try:
        if start.get("dateTime") and end.get("dateTime"):
            def local(value):
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return (parsed.astimezone(ZoneInfo("America/Phoenix")).replace(tzinfo=None)
                        if parsed.tzinfo else parsed)
            return local(start["dateTime"]), local(end["dateTime"])
        if start.get("date") and end.get("date"):
            return datetime.combine(date.fromisoformat(start["date"]), clock_time.min), datetime.combine(date.fromisoformat(end["date"]), clock_time.min)
    except (TypeError, ValueError):
        return None
    return None

def authorization_url(client_id, redirect_uri, state):
    return AUTH_URL+"?"+urllib.parse.urlencode({"client_id":client_id,"redirect_uri":redirect_uri,"response_type":"code","scope":" ".join(SCOPES),"access_type":"offline","prompt":"consent","include_granted_scopes":"true","state":state})
