"""A Reflect conversation can append the athlete's own words to exactly one workout."""
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from core.notify import routes as notify
from database import get_current_user_id
from . import recovery, shoes, source_policy


def requested(url):
    return "reflection_workout_id" in parse_qs(urlsplit(url).query, keep_blank_values=True)


def target(db, url):
    uid = get_current_user_id()
    page = urlsplit(url)
    ids = parse_qs(page.query, keep_blank_values=True).get("reflection_workout_id", [])
    if (page.scheme or page.netloc or len(ids) != 1 or not ids[0].isascii()
            or not ids[0].isdigit() or len(ids[0]) > 18 or not int(ids[0])
            or not source_policy.trainer_ai_access(db, uid)["allowed"]):
        raise ValueError
    store = shoes.ShoeStore(db)
    row = store._workout(int(ids[0]))
    if (row["strava_deleted_at"] or (row["activity_type"] or "").lower() not in shoes.RUN_TYPES
            or not row["external_id"]):
        raise ValueError
    if page.path != "/apps/trainer":
        prefix = "/apps/trainer/run/"
        key = page.path.removeprefix(prefix)
        if not page.path.startswith(prefix) or not key.isalnum() or store.workout_id(key) != row["id"]:
            raise ValueError
    stamp = shoes.local_timestamp(row["started_at_local"] or row["started_at"])
    if not stamp:
        raise ValueError
    return uid, row["id"], str(row["external_id"]), stamp[:16], page.path


def open_note(db, url):
    binding = target(db, url)
    token = secrets.token_urlsafe(24)
    with db._write_lock:
        conn = db.connect()
        conn.execute("""CREATE TABLE IF NOT EXISTS tr_reflect_threads (
            token TEXT PRIMARY KEY, user_id INTEGER, workout_id INTEGER, external_id TEXT,
            stamp TEXT, path TEXT, expires REAL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tr_reflect_sends (
            token TEXT, submission TEXT, digest TEXT, PRIMARY KEY(token,submission))""")
        db._ensure_column(conn.cursor(), "tr_reflect_sends", "digest", "TEXT DEFAULT ''")
        conn.execute("DELETE FROM tr_reflect_sends WHERE token IN "
                     "(SELECT token FROM tr_reflect_threads WHERE expires<=?)", (time.time(),))
        conn.execute("DELETE FROM tr_reflect_threads WHERE expires<=?", (time.time(),))
        conn.execute("INSERT INTO tr_reflect_threads VALUES (?,?,?,?,?,?,?)", (token, *binding, time.time()+3600))
        db._commit()
    return {"token": token, "prompt": f"How did the run on {binding[3].replace('T', ' at ')} feel? "
            "Send saves each message to this run. No effort score needed."}


def check(db, message):
    binding = target(db, message.page_url)
    row = db.connect().execute(
        "SELECT user_id, workout_id, external_id, stamp, path FROM tr_reflect_threads "
        "WHERE token=? AND expires>?", (message.reflect_thread, time.time())).fetchone()
    if (not row or tuple(row) != binding or not 12 <= len(message.submission) <= 64
            or not message.content.strip() or len(message.content) > 1000):
        raise ValueError
    return binding


def effort(text):
    """Only accept a directly labelled overall score. Unlabelled fractions stay in the note."""
    words = text.lower().replace(":", " ").replace("=", " ").split()
    for i, word in enumerate(words):
        if word == "rpe" or (word == "effort" and i and words[i-1] == "overall"):
            value = next(iter(words[i+1:]), "").rstrip(".,!").removesuffix("/10")
            if value in {str(n) for n in range(1, 11)}:
                return int(value)


def _digest(message):
    return hashlib.sha256(message.content.encode()).hexdigest()


def received(db, message):
    row = db.connect().execute("SELECT digest FROM tr_reflect_sends WHERE token=? AND submission=?",
                               (message.reflect_thread, message.submission)).fetchone()
    if row and row[0] != _digest(message):
        raise ValueError
    return bool(row)


def append(db, message):
    with db._write_lock:
        uid, workout, external, _, _ = check(db, message)
        store = shoes.ShoeStore(db)
        conn = db.connect()
        key = (message.reflect_thread, message.submission)
        if received(db, message):
            return
        old = store.for_run(workout)["note"]
        note = " ".join((old + " " + message.content).split())
        if len(note) > 8000:
            raise ValueError
        # The receipt and the append share ShoeStore's commit and backup.
        conn.execute("INSERT INTO tr_reflect_sends VALUES (?,?,?)", (*key, _digest(message)))
        try:
            store.save(workout, feel=effort(message.content), note=note)
        except Exception:
            if conn.in_transaction:
                conn.execute("DELETE FROM tr_reflect_sends WHERE token=? AND submission=?", key)
            raise
        recovery.answer_open_for_runs(db, notify.store(), uid, {external}, note)


NOTE_TOOL = {"name": "trainer_save_run_reflection", "description": "Append this message to the selected run.",
             "input_schema": {"type": "object", "properties": {"target": {"type": "string", "enum": ["selected"]}},
                              "required": ["target"]}}

READS = ("trainer_run", "trainer_speed", "trainer_shoes", "trainer_this_week", "trainer_log_totals",
         "trainer_recovery", "trainer_injury_history", "trainer_aerobic_history")
WRITES = {"trainer_set_run_shoes": ("run_id", "date", "time", "latest", "shoe_id"),
          "trainer_save_recovery": ("answer", "read", "where"),
          "trainer_injury_record": ("statement",)}


def dock_tools(toolset):
    schemas = []
    for name in (*READS, *WRITES):
        tool = toolset.tools[name]
        if tool.destructive or (not tool.read_only and name not in WRITES):
            continue
        spec = tool.schema()["inputSchema"]
        if name in WRITES:
            spec["properties"] = {key: spec["properties"][key] for key in WRITES[name]}
        schemas.append({"name": name, "description": tool.title, "input_schema": spec})
    return schemas


def _details(db, uid, name, args):
    if name == "trainer_set_run_shoes":
        store = shoes.ShoeStore(db)
        workout = store.workout_id(args["run_id"])
        row = store._workout(workout)
        pair = db.connect().execute("SELECT name FROM trainer_shoes WHERE user_id=? AND id=?",
                                    (uid, args["shoe_id"])).fetchone()
        if (not pair or row["strava_deleted_at"] or (row["activity_type"] or "").lower() not in shoes.RUN_TYPES
                or db.connect().execute("SELECT 1 FROM tr_run_shoe_choices WHERE user_id=? AND workout_id=? "
                                        "AND copy_of IS NOT NULL", (uid, workout)).fetchone()):
            raise ValueError
        stamp = shoes.local_timestamp(row["started_at_local"] or row["started_at"])
        return f"Use {pair[0]} for the run on {stamp[:16].replace('T', ' at ')}?", workout
    if name == "trainer_save_recovery":
        checkin = recovery.open_checkin(db, uid) or {}
        return "Save this recovery check-in? " + " / ".join(args.values()), checkin.get("id")
    if name == "trainer_injury_record":
        return "Add this to injury history? " + args["statement"], None
    raise ValueError


def preview(db, message, name, args):
    uid = get_current_user_id()
    if not source_policy.trainer_ai_access(db, uid)["allowed"]:
        raise ValueError
    if name == "trainer_set_run_shoes":
        store = shoes.ShoeStore(db)
        if "run_id" not in args:
            workout = store.find_run(args.get("date"), args.get("time"), args.get("latest") is True)
            args = {"run_id": str(store._workout(workout)["external_id"]), "shoe_id": args["shoe_id"]}
        if set(args) != {"run_id", "shoe_id"}:
            raise ValueError
        path = urlsplit(message.page_url).path
        if path.startswith("/apps/trainer/run/") and store.workout_id(path.split("/")[-1]) != store.workout_id(args["run_id"]):
            raise ValueError
    elif name == "trainer_injury_record":
        args = {"statement": message.content}
    elif name == "trainer_save_recovery":
        args["answer"] = message.content
    details = _details(db, uid, name, args)
    token = "trainer:" + secrets.token_urlsafe(24)
    conn = db.connect()
    conn.execute("""CREATE TABLE IF NOT EXISTS tr_dock_previews (
        token TEXT PRIMARY KEY, user_id INTEGER, page TEXT, payload TEXT, expires REAL)""")
    conn.execute("DELETE FROM tr_dock_previews WHERE expires<=?", (time.time(),))
    conn.execute("INSERT INTO tr_dock_previews VALUES (?,?,?,?,?)",
                 (token, uid, urlsplit(message.page_url).path, json.dumps([name, args, details]), time.time()+600))
    db._commit()
    return details[0], token


def confirm(db, message, toolset):
    from core.connector.subscription import validate
    uid = get_current_user_id()
    with db._write_lock:
        conn = db.connect()
        row = conn.execute("SELECT payload FROM tr_dock_previews WHERE token=? AND user_id=? AND page=? AND expires>?",
                           (message.confirmation_token, uid, urlsplit(message.page_url).path, time.time())).fetchone()
        if not row or not source_policy.trainer_ai_access(db, uid)["allowed"]:
            raise ValueError
        name, args, details = json.loads(row[0])
        schemas = {t["name"]: t["input_schema"] for t in dock_tools(toolset)}
        validate(args, schemas[name])
        if name not in WRITES or tuple(details) != _details(db, uid, name, args):
            raise ValueError
        conn.execute("UPDATE tr_dock_previews SET expires=0, payload='' WHERE token=?", (message.confirmation_token,))
        db._commit()
        toolset.call(name, args)
