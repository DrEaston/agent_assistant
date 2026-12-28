"""notify_me: any assistant (Claude, ChatGPT, a build) can push him a short note (Studio #199).

The note goes in For you and, through the usual push path (core/notify/push.py), to his phone: quiet hours hold
it until morning. One push per sender every five minutes; a note sent again while the same one still waits is
collapsed into it; extra notes land in For you without a push. Only the signed-in person is ever notified.
"""

import hashlib
import time

from core.connector.tools import Tool, ToolError, ToolSet, connector_app
from database import get_current_user_id

from . import routes as notify_routes

SENDERS = {"claude": "Claude", "chatgpt": "ChatGPT", "codex": "Codex", "duet": "Claude Duet"}
URGENCIES = ("normal", "now")
MAX_MESSAGE = 200
MAX_OPTION = 30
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


def _options(value):
    if not value:
        return []
    if not isinstance(value, (list, tuple)):
        raise ToolError("options is a list of 2 to 4 short answers.")
    options = []
    for item in value:
        label = " ".join(str(item or "").split())[:MAX_OPTION]
        if label and label not in options:
            options.append(label)
    if not 2 <= len(options) <= 4:
        raise ToolError("options needs 2 to 4 different short answers (or leave it out for a plain note).")
    return options


def _recent_push(conn, user_id, sender, since):
    return conn.execute("SELECT 1 FROM dieter_notifications WHERE user_id = ? AND kind = ? AND push = 1 AND "
                        "substr(key, 1, ?) = ? AND created_at > ? LIMIT 1",
                        (user_id, KIND, len(f"note:{sender}:"), f"note:{sender}:", since)).fetchone() is not None


def notify(user_id, message, link="", urgency="normal", sender="claude", options=None, reply_to=""):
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
    options = _options(options)
    reply_to = " ".join(str(reply_to or "").split())[:60]
    store = notify_routes.store()
    if store is None:
        raise ToolError("Notifications aren't set up on this Dieter.")
    now = time.time()
    # Two notes are the same only if words, link, urgency and buttons all match (Studio #225).
    same = "\n".join((message.lower(), link, urgency, "|".join(options), reply_to))
    base = f"note:{sender}:{hashlib.sha1(same.encode()).hexdigest()[:12]}"
    conn = store._conn()
    waiting = conn.execute("SELECT id FROM dieter_notifications WHERE user_id = ? AND (key = ? OR key LIKE ?) "
                           "AND done_at IS NULL AND dismissed_at IS NULL LIMIT 1", (user_id, base, base + ":%")).fetchone()
    if waiting:
        return {"id": waiting["id"], "pushed": False, "collapsed": True}
    key = base
    if store.item(user_id, key):  # he already cleared that one: this is a new note with the same words
        stamp = int(now * 1000)
        while store.item(user_id, f"{base}:{stamp}"):
            stamp += 1
        key = f"{base}:{stamp}"
    gap = NOW_GAP if urgency == "now" else PUSH_GAP
    push = not _recent_push(conn, user_id, sender, now - gap)
    item_id = store.post(user_id, "assistant", key, f"{SENDERS[sender]}: {message}", link,
                         body=f"From {SENDERS[sender]}" + (" (urgent)" if urgency == "now" else "")
                         + (" · tap an answer" if options else ""),
                         kind=KIND, push=push, options=options, reply_to=reply_to)
    if item_id is None:
        raise ToolError("The note couldn't be saved; try again.")
    return {"id": item_id, "pushed": push, "collapsed": False}


def notify_me(args):
    user_id = get_current_user_id()
    if not user_id:
        raise ToolError("Sign in first.")
    result = notify(user_id, args.get("message"), args.get("link") or "", args.get("urgency") or "normal",
                    args.get("sender") or "claude", args.get("options"), args.get("reply_to") or "")
    if result["collapsed"]:
        message = "The same note is already waiting in his For you list, so no second push."
    elif result["pushed"]:
        message = ("It's in his For you list with a push to his phone (held until morning in quiet hours, "
                   "9 PM to 7 AM).")
    else:
        message = ("It's in his For you list. No push: you sent him one in the last few minutes, so this one "
                   "waits there quietly.")
    if args.get("options"):
        message += " He answers with a tap; read it with notify_answers."
    return {"posted": True, "id": result["id"], "pushed": result["pushed"], "message": message}


def notify_answers(args):
    """His taps on questions this agent asked, unread ones by default."""
    user_id = get_current_user_id()
    if not user_id:
        raise ToolError("Sign in first.")
    sender = str(args.get("sender") or "").strip().lower()
    if sender and sender not in SENDERS:
        raise ToolError("sender is one of: " + ", ".join(SENDERS) + ".")
    store = notify_routes.store()
    if store is None:
        raise ToolError("Notifications aren't set up on this Dieter.")
    rows = store.answers(user_id, sender, " ".join(str(args.get("reply_to") or "").split()),
                         unread=not args.get("include_read"), mark_read=not args.get("peek"))
    return {"answers": [{"id": r["id"], "sender": r["key"].split(":")[1], "question": r["title"].split(": ", 1)[-1],
                         "answer": r["answer"], "reply_to": r["reply_to"], "answered_at": r["answered_at"]}
                        for r in rows],
            "note": "Taps only answer your question; they never approve spending, deleting or a change to how a page looks."}


def notify_dismiss(args):
    user = get_current_user_id()
    agent = str(connector_app.get() or "").strip()
    if not user or not agent:
        raise ToolError("A signed-in connector is required.")
    reason = " ".join(str(args.get("reason") or "").split())
    item = args.get("item_id")
    if type(item) is not int or item < 1 or not reason or len(reason) > 300:
        raise ToolError("Give one item id and a reason of 1 to 300 characters.")
    try:
        return notify_routes.store().dismiss_settled(user, item, agent, reason)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def tools():
    return ToolSet("notify", [
        Tool("notify_me", "Push him a short note",
             "Ping him on his phone with a short note when something needs him or he asked to be told, e.g. "
             "\"the installer is waiting for you to press Enter\". It goes in his For you list with a push (one "
             "push per sender every 5 minutes; the same note again is collapsed; quiet hours hold it until "
             "morning). Plain words, under 200 characters, nothing secret. link: a Dieter page (/...) or an "
             "https:// address that opens when he taps it. urgency now: skips the 5-minute wait (still at most "
             "one a minute). options: 2 to 4 short answers (under 30 characters) turns it into a question with "
             "buttons; his tap clears the note and you read it with notify_answers. reply_to: your worker id, so "
             "the answer can be matched to you. His answer is never approval to spend, delete or change how a "
             "page looks.",
             notify_me, {"message": {"type": "string"},
                         "link": {"type": "string"},
                         "urgency": {"type": "string", "enum": list(URGENCIES)},
                         "sender": {"type": "string", "enum": list(SENDERS),
                                    "description": "Who is sending it: you."},
                         "options": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4},
                         "reply_to": {"type": "string"}},
             ("message",)),
        Tool("notify_dismiss", "Dismiss one settled reminder",
             "Dismiss one For you item only if Dieter can verify its source is settled. Your agent name and reason "
             "appear in Lately. Cannot approve or dismiss a pending decision.",
             notify_dismiss, {"item_id": {"type": "integer"}, "reason": {"type": "string"}},
             ("item_id", "reason")),
        Tool("notify_answers", "Read his taps on your questions",
             "The answers he tapped on questions sent with notify_me options. Returns the ones you haven't read "
             "yet and marks them read. sender: only your own (claude, chatgpt, codex, duet). reply_to: only those "
             "sent with that worker id. peek: don't mark read. include_read: also ones already read.",
             notify_answers, {"sender": {"type": "string", "enum": list(SENDERS)},
                              "reply_to": {"type": "string"}, "peek": {"type": "boolean"},
                              "include_read": {"type": "boolean"}}, ()),
    ])
