"""notify_me: any assistant (Claude, ChatGPT, a build) can push him a short note (Studio #199).

The note goes in For you and, through the usual push path (core/notify/push.py), to his phone: quiet hours hold
it until morning. One push per sender every five minutes; a note sent again while the same one still waits is
collapsed into it; extra notes land in For you without a push. Only the signed-in person is ever notified.
"""

import hashlib
import time

from core.connector.tools import Tool, ToolError, ToolSet
from database import get_current_user_id

from . import routes as notify_routes

SENDERS = {"claude": "Claude", "chatgpt": "ChatGPT", "codex": "Codex", "duet": "Claude Duet"}
URGENCIES = ("normal", "now")
MAX_MESSAGE = 200
PUSH_GAP = 5 * 60  # one push per sender in this window
NOW_GAP = 60  # "now" skips the five-minute wait, but never more than one a minute
KIND = "note"


def _link(value):
    link = str(value or "").strip()
    if not link:
        return ""
    if link.startswith("/") and not link.startswith("//"):
        return link[:500]
    if link.lower().startswith("https://") and " " not in link:
        return link[:500]
    raise ToolError("link is a page on Dieter (starting with /) or an https:// address.")


def _recent_push(conn, user_id, sender, since):
    return conn.execute("SELECT 1 FROM dieter_notifications WHERE user_id = ? AND kind = ? AND push = 1 AND "
                        "substr(key, 1, ?) = ? AND created_at > ? LIMIT 1",
                        (user_id, KIND, len(f"note:{sender}:"), f"note:{sender}:", since)).fetchone() is not None


def notify(user_id, message, link="", urgency="normal", sender="claude"):
    """Post the note for user_id. Returns {"id", "pushed", "collapsed"}."""
    message = " ".join(str(message or "").split())
    if not message:
        raise ToolError("Give the note a short message.")
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE - 1].rstrip() + "…"
    sender = str(sender or "claude").strip().lower()
    if sender not in SENDERS:
        raise ToolError("sender is one of: " + ", ".join(SENDERS) + ".")
    urgency = str(urgency or "normal").strip().lower()
    if urgency not in URGENCIES:
        raise ToolError("urgency is normal or now.")
    link = _link(link)
    store = notify_routes.store()
    if store is None:
        raise ToolError("Notifications aren't set up on this Dieter.")
    now = time.time()
    key = f"note:{sender}:{hashlib.sha1(message.lower().encode()).hexdigest()[:12]}"
    existing = store.item(user_id, key)
    if existing and not (existing.get("done_at") or existing.get("dismissed_at")):
        return {"id": existing["id"], "pushed": False, "collapsed": True}
    if existing:  # he already cleared that one: this is a new note with the same words
        key = f"{key}:{int(now)}"
    conn = store._conn()
    gap = NOW_GAP if urgency == "now" else PUSH_GAP
    push = not _recent_push(conn, user_id, sender, now - gap)
    item_id = store.post(user_id, "assistant", key, f"{SENDERS[sender]}: {message}", link,
                         body=f"From {SENDERS[sender]}" + (" (urgent)" if urgency == "now" else ""),
                         kind=KIND, push=push)
    return {"id": item_id, "pushed": push, "collapsed": False}


def notify_me(args):
    user_id = get_current_user_id()
    if not user_id:
        raise ToolError("Sign in first.")
    result = notify(user_id, args.get("message"), args.get("link") or "", args.get("urgency") or "normal",
                    args.get("sender") or "claude")
    if result["collapsed"]:
        message = "The same note is already waiting in his For you list, so no second push."
    elif result["pushed"]:
        message = ("It's in his For you list with a push to his phone (held until morning in quiet hours, "
                   "9 PM to 7 AM).")
    else:
        message = ("It's in his For you list. No push: you sent him one in the last few minutes, so this one "
                   "waits there quietly.")
    return {"posted": True, "pushed": result["pushed"], "message": message}


def tools():
    return ToolSet("notify", [
        Tool("notify_me", "Push him a short note",
             "Ping him on his phone with a short note when something needs him or he asked to be told, e.g. "
             "\"the installer is waiting for you to press Enter\". It goes in his For you list with a push (one "
             "push per sender every 5 minutes; the same note again is collapsed; quiet hours hold it until "
             "morning). Plain words, under 200 characters, nothing secret. link: a Dieter page (/...) or an "
             "https:// address that opens when he taps it. urgency now: skips the 5-minute wait (still at most "
             "one a minute).",
             notify_me, {"message": {"type": "string"},
                         "link": {"type": "string"},
                         "urgency": {"type": "string", "enum": list(URGENCIES)},
                         "sender": {"type": "string", "enum": list(SENDERS),
                                    "description": "Who is sending it: you."}},
             ("message",)),
    ])
