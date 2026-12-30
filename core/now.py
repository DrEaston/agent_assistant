"""The Now screen (docs/now_screen_plan.md, step 1): what's running, what needs him, how long, in one list.

Built from what already exists: running Chat builds (core/chat/builds.py), For you (core/notify), the Board's
questions, and the things Claude could start on (core/notify add_startable). Nothing new is saved. The order is
priority, then quickest, then oldest (his answer, Dec 5); the minutes are estimates by kind of item.
"""

import hashlib
import re
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

# What Assistant's Board knows (questions, sessions, last runs, PC projects, answering a question). Assistant adds
# these at startup with register(); Studio reads them with source(), so neither app imports the other.
_sources = {}


def register(name, fn):
    _sources[name] = fn


def source(name, default=None):
    return _sources.get(name, default)


PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
# Rough minutes by kind of item (the plan's table); a to-do is his own work, not a hand-off, so it has none.
MINUTES = {"question": 2, "question_buttons": 1, "recovery": 1, "approval": 1, "change": 3, "plan": 10, "report": 2,
           "todo": None}
STUDIO_TITLE = re.compile(r"Studio #(\d+)")
def _minutes_text(items):
    total = sum(i["minutes"] or 0 for i in items)
    count = len(items)
    head = f"{count} thing{'s' if count != 1 else ''}"
    return f"{head}, about {total} min" if total else head


def _kind(item):
    """What kind of thing a For you item is, for its minutes and its action."""
    kind = item.get("kind") or ""
    title = (item.get("title") or "").lower()
    if kind == "merge":
        return "plan" if "plan" in title else "change"
    if kind == "recovery":
        return "recovery"
    if kind == "project-action":
        return "project-action"
    if kind == "todo":
        return "todo"
    if item.get("app") in ("logbook", "media", "memory"):
        return "approval"
    if kind == "question":
        return "question"
    return "report"


# What each kind of Waiting-on-you item says to do (Studio #420): a badge, one plain line, and the main button.
ACTIONS = {
    "plan": ("Merge review", "Read the summary, then merge if it looks right.", "Review & merge"),
    "change": ("Merge review", "Read the summary, then merge if it looks right.", "Review & merge"),
    "question": ("Decision needed", "Read the question, then answer it.", "Answer question"),
    "question_buttons": ("Decision needed", "Read the question, then tap an answer.", "Answer question"),
    "approval": ("Approve", "Read what is proposed, then approve it or dismiss it.", "Review & approve"),
    "project-action": ("Your task", "Open the project to take this step.", "Open project"),
    "todo": ("Your task", "Do this, then tap Mark done.", "Open"),
    "recovery": ("Read & clear", "Read what happened, then dismiss it.", "Open"),
    "report": ("Read & clear", "Read it, then dismiss it.", "Open"),
}


def capability_warning(name, needs, online):
    """Explain why a queued build cannot start, even when some slots are free."""
    required = " and ".join(needs) if len(needs) < 3 else ", ".join(needs[:-1]) + " and " + needs[-1]
    problem = "No single online Codex worker can take" if online else "No Codex worker is online for"
    return f"{problem} {name}. Bring one PC online with {required}, or split the work into separate steps."


def _ready_item(item):
    """Add the capability and runner explanation shown beside queued work."""
    from core.backlog import REQUIREMENT_LABELS

    row = dict(item, minutes=None)
    requirements = [r for r in row.get("execution_requirements") or [] if r in REQUIREMENT_LABELS]
    row["needs"] = " and ".join(REQUIREMENT_LABELS[r] for r in requirements)
    row["runner"] = "Codex on your PC" if requirements else "Claude or Codex"
    return row


def _running(builds, now):
    rows = []
    for b in builds:
        title = b.get("title") or "Chat"
        mins = max(int((now - (b.get("created_at") or now)) / 60), 0)
        try:
            last = (json.loads(b.get("progress") or "[]") or [{}])[-1].get("line", "")
        except (ValueError, AttributeError, IndexError):
            last = ""
        rows.append({"title": title, "runner": "Codex" if b.get("model") == "codex" else "Claude",
                     "progress": last, "claims": b.get("claims") or "", "chat_url": f"/chat/{b['chat_id']}", "pull_request": b.get("pull_request"),
                     "status": "starting" if b["status"] == "starting" else f"working {mins} min" if mins else "working",
                     "report_id": int(m.group(1)) if (m := STUDIO_TITLE.match(title)) else None})
    return rows


def projected_work(reports, running, duration_estimates=None):
    """Dependency-aware ordinal projection. No clock times are manufactured for queued work."""
    duration_estimates = duration_estimates or {}
    running_ids = {row.get("report_id") for row in running}
    blocked, candidates = [], []
    for report in reports:
        row = dict(report)
        row["id"] = int(row["id"])
        deps = [int(n) for n in row.get("blocked_by") or []]
        row["dependency_links"] = [{"id": n, "url": f"/apps/issues/{n}"} for n in deps]
        row["url"] = f"/apps/issues/{row['id']}"
        row["waiting_days"] = max(int(row.get("age_days") or 0), 0)
        if deps or row.get("open_questions"):
            row["reason"] = ("Waiting for " + ", ".join(f"#{n}" for n in deps)) if deps else "Waiting for an answer"
            blocked.append(row)
        else:
            candidates.append(row)
    candidates.sort(key=lambda r: (0 if r["id"] in running_ids else 1,
                                   PRIORITY_RANK.get(r.get("priority"), 1), r["id"]))
    for position, row in enumerate(candidates, 1):
        runner = "codex" if row.get("execution_requirements") else "claude"
        row["runner"] = "Codex on your PC" if runner == "codex" else "Claude or Codex"
        row["position"], row["running"] = position, row["id"] in running_ids
        row["estimate_minutes"] = duration_estimates.get(runner)
        row["estimate_text"] = (f"roughly {row['estimate_minutes']} min (estimate)"
                                if row["estimate_minutes"] else "duration unknown")
        row["critical"] = any(row["id"] in (other.get("blocked_by") or []) for other in reports)
    blocked.sort(key=lambda r: (-len(r.get("blocked_by") or []), -r["waiting_days"], r["id"]))
    claude_running = sum(1 for row in running if row.get("runner") == "Claude")
    codex_running = sum(1 for row in running if row.get("runner") == "Codex")
    capacity = [f"Claude: {max(3 - claude_running, 0)} of 3 slots idle",
                f"Codex: {'busy' if codex_running else 'idle if the PC worker is online'}"]
    return {"projected": candidates, "blocked": blocked, "capacity": capacity,
            "known_runners": sorted({r["runner"] for r in candidates})}


def build_now(*, builds, for_you, questions, startables, runs=(), pulls=(), away=(), sessions=(), completed=(),
              reports=(), duration_estimates=None, duration_samples=None, waits=None, now=None):
    """The three sections. builds: running Chat builds; for_you: For you items; questions: the Board's open
    questions ([{project_id, project, question, since}]); startables: add_startable items; away: projects whose
    work lives on his PC and have a next action ([{id, name, next, lives_label}]): Claude's builds can't reach them."""
    now = now or time.time()
    running = _running(builds, now)
    for s in sessions:
        mins = max(int((now - (s.get("started_at") or now)) / 60), 0)
        running.append({"title": f"Claude session: {s['project']}", "progress": "", "chat_url": f"/projects/{s['project_id']}",
                        "pull_request": None, "status": f"working {mins} min" if mins else "working", "report_id": None})
    running_reports = {r["report_id"] for r in running if r["report_id"]}

    needs = []
    answered_inline = set()
    for q in questions:
        answered_inline.add(f"ask:{q['project_id']}")
        needs.append({"kind": "question", "title": q["project"], "detail": q["question"], "body": q["question"], "sub": "", "app_label": "Assistant",
                      "notification_id": None, "todo_id": None, "posted": False, "option_list": [],
                      "badge": "Decision needed", "what_to_do": "Read the question, then type your answer.",
                      "cta_label": "Answer question", "minutes": q.get("minutes") or MINUTES["question"],
                      "priority": "normal", "since": q.get("since") or now, "answer_project": q["project_id"],
                      "url": f"/projects/{q['project_id']}"})
    for item in for_you:
        if (item.get("key") or "").rsplit(":", 1)[0] in answered_inline:
            continue  # a project question: shown above with its answer box
        kind = _kind(item)
        title = item.get("title") or ""
        detail = item.get("sub") or item.get("body") or ""
        preview = None
        if item.get("app") == "studio" and kind in ("question", "question_buttons"):
            from core.preview_links import question_preview

            preview = question_preview(f"{title} {detail}")
        badge, what_to_do, cta = ACTIONS.get(kind, ACTIONS["report"])
        options = item.get("option_list") or []
        if options:
            badge, what_to_do = "Decision needed", "Read the question, then tap an answer."
        needs.append({"kind": kind, "title": title, "detail": detail, "preview": preview,
                      "body": item.get("body") or "", "sub": item.get("sub") or "",
                      "app_label": item.get("app_label") or "", "notification_id": item.get("id"),
                      "todo_id": item.get("todo_id"), "posted": bool(item.get("posted")), "option_list": list(options),
                      "badge": badge, "what_to_do": what_to_do, "cta_label": cta,
                      "minutes": item.get("minutes") or MINUTES.get(kind),
                      "priority": "normal", "since": item.get("created_at") or now, "url": item.get("url") or "/notifications",
                      "merge": kind in ("plan", "change")})
    needs.sort(key=lambda i: (PRIORITY_RANK.get(i["priority"], 1), i["minutes"] is None, i["minutes"] or 0, i["since"]))

    ready = [_ready_item(s) for s in startables if s.get("id") not in running_reports]
    ready.sort(key=lambda s: PRIORITY_RANK.get(s.get("priority"), 1))
    ready = ready[:3]
    done = [{"title": b.get("title") or "Chat", "runner": "Codex" if b.get("model") == "codex" else "Claude",
             "chat_url": f"/chat/{b['chat_id']}", "pull_request": b.get("pull_request")} for b in completed]
    projection = projected_work(reports, running, duration_estimates) if reports else {"projected": [], "blocked": [], "capacity": [], "known_runners": []}
    from core import backlog as core_backlog

    claude_running = sum(1 for r in running if r.get("runner") == "Claude")
    backlog = core_backlog.build(list(reports), running_reports, duration_samples,
                                 {"claude": max(3 - claude_running, 0),
                                  "codex": 1 if not any(r.get("runner") == "Codex" for r in running) else 0,
                                  # Pull-only Antigravity has no worker-presence signal, so its forecast is unknown.
                                  "antigravity": None, "deepseek": None}, waits)
    return {"running": running, "projection": projection, "backlog": backlog, "needs": needs, "needs_summary": _minutes_text(needs) if needs else "",
            "ready": ready, "runs": list(runs), "pulls": [dict(p) for p in pulls],
            "away": [dict(a) for a in away], "done": done}


# The times of his daily pushes, his time zone (Curtis, Dec 5: up to 3 a day). The hourly clock sends each at the
# first tick at or after its time, up to 3 hours late, so 12:30 goes at the 1 pm tick.
PUSH_SLOTS = (("09:00", 9, 0), ("12:30", 12, 30), ("17:30", 17, 30))
PUSH_WINDOW = 3 * 3600


def due_slot(now, zone):
    """(day, slot) of the push time we're in, or None. Slots are only ever between 9:00 and 20:30: never quiet hours."""
    local = datetime.fromtimestamp(now, ZoneInfo(zone))
    minutes = local.hour * 60 + local.minute
    for name, hour, minute in reversed(PUSH_SLOTS):
        late = (minutes - (hour * 60 + minute)) * 60
        if 0 <= late < PUSH_WINDOW:
            return local.date().isoformat(), name
    return None


def digest(data):
    """(title, body, signature) for the push, or None when nothing needs him. The signature changes when the list does."""
    # build_now receives the freshly classified For you set. Never accept a cached count or estimate here.
    needs = data.get("needs") or []
    if not needs:
        return None
    count = len(needs)
    total = sum(i["minutes"] or 0 for i in needs)
    title = f"{count} thing{'s' if count != 1 else ''} need{'' if count != 1 else 's'} you"
    if total:
        title += f", about {total} min"
    body = needs[0]["title"] + (f" and {count - 1} more" if count > 1 else "")
    seen = "|".join(sorted(f"{i['kind']}:{i['title']}:{i.get('detail', '')}" for i in needs))
    return title, body, hashlib.sha1(seen.encode()).hexdigest()[:12]


def push_digest(push, user_id, data, now, zone):
    """Send his daily push if it's time, something needs him and the list changed since the last one. True if sent."""
    slot = due_slot(now, zone)
    if not slot:
        return False
    day, name = slot
    sent_today, last = push.digest_state(user_id, day, name)
    message = digest(data)
    if sent_today or not message or message[2] == last:
        return False
    title, body, signature = message
    push.send(user_id, title, body, "/apps/issues/now", tag="now-digest")
    push.digest_sent(user_id, day, name, signature)
    return True
