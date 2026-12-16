"""System incidents vs. Curtis's own to-dos (Studio #250).

Unanswered agent messages, failed main test runs, overdue reviews and quiet meters are the agents' to recover from.
They stay on Studio's Now (System incidents) with severity, owner and backup, evidence, status and the next recovery
step, and a critical one still pushes to his phone, but none becomes a task on his To do list. Only an escalation that
names what he must do and why the agents can't (human_action, human_reason) goes on his list, once, and it leaves when
the escalation is verified recovered or closed.
"""

import time

from core.coordination.store import human_action_key

CRITICAL = ("high", "urgent")


def unanswered_key(message_id):
    return f"coord-unanswered:{int(message_id)}"


def post_human_action(notifier, user_id, message):
    """Put one human-action escalation on his To do (deduplicated by its key)."""
    if not message or not message.get("human_action") or message.get("status") in ("verified", "closed"):
        return None
    return notifier.post(
        user_id, "studio", human_action_key(message["id"]), f"Needed from you: {message['human_action']}"[:200],
        url="/apps/issues/now#incidents",
        body=(f"Why the agents can't: {message['human_reason']} "
              f"Incident: agent message #{message['id']}, {message['title']}.")[:500],
        kind="coordination", push=message.get("severity") in CRITICAL, owner="curtis")


def sync(coordination, notifier, user_id, now=None, away=None):
    """The hourly pass: redeliver or surface unanswered messages as incidents (pushed only when critical), add
    human-action escalations to his To do, and clear the ones that were answered or recovered. away: agents that
    can't act right now (Studio #220), so their messages are held rather than raised."""
    now = time.time() if now is None else now
    for key in coordination.answered_notification_keys():
        notifier.done(user_id, key)
    for key in coordination.recovered_human_action_keys():
        notifier.done(user_id, key)
    for message in coordination.overdue(now, away=away):
        if message["action"] != "notify_curtis":
            continue
        waited = int((now - message["last_delivered_at"]) / 60)
        notifier.post(
            user_id, "studio", unanswered_key(message["id"]), f"Agent message #{message['id']} has no answer",
            url="/apps/issues/now#incidents",
            body=(f"{message['owner_role']} and backup {message['backup_role']} did not acknowledge "
                  f"{message['title']} after {waited} minutes and a redelivery."),
            kind="coordination", push=message.get("severity") in CRITICAL, owner="agents")
    for message in coordination.human_actions():
        post_human_action(notifier, user_id, message)


STEPS = {
    "detected": "Waiting for an owner to take it.",
    "owner_named": "Waiting for {owner} to acknowledge (backup {backup}).",
    "acknowledged": "{owner} to start recovery.",
    "recovering": "{owner} to verify the fix with evidence.",
    "open": "Waiting for {owner} to answer (backup {backup}).",
}


def view(coordination, notifier, user_id, now=None):
    """What Now shows under System incidents: open escalations and unanswered messages, then agent-owned alerts with
    no message behind them (a quiet usage meter, for instance)."""
    out, keys = [], set()
    try:
        rows = coordination.incidents()
    except Exception as exc:
        print(f"Warning: system incidents couldn't load: {type(exc).__name__}")
        rows = []
    for m in rows:
        keys.add(m.get("dedup_key"))
        owner, backup = m.get("owner_role") or m.get("recipient_role"), m.get("backup_role") or "none"
        if m["status"] == "blocked":
            step = f"Blocked: {m.get('latest_note') or 'see the latest note'}"
        else:
            step = STEPS.get(m["status"], "").format(owner=owner, backup=backup)
        out.append({"title": f"#{m['id']} {m['title']}", "severity": m.get("severity") or "medium",
                    "owner": owner, "backup": backup, "status": m["status"].replace("_", " "),
                    "next_step": step, "latest_note": "" if m["status"] == "blocked" else m.get("latest_note", ""),
                    "evidence": [e for e in m.get("evidence") or [] if str(e).startswith(("https://", "/"))][:3],
                    "report_id": m.get("related_report_id") or m.get("linked_report_id"),
                    "human_action": m.get("human_action") or ""})
    try:
        alerts = notifier.incidents(user_id, now=now) if notifier is not None else []
    except Exception as exc:
        print(f"Warning: agent-owned alerts couldn't load: {type(exc).__name__}")
        alerts = []
    for a in alerts:
        if a.get("kind") == "coordination" or a.get("key") in keys:
            continue  # its agent message is already listed above
        out.append({"title": a["title"], "severity": "high" if a.get("push") else "medium", "owner": "agents",
                    "backup": "", "status": "open", "next_step": a.get("body") or "", "latest_note": "",
                    "evidence": [a["url"]] if str(a.get("url") or "").startswith(("https://", "/")) else [],
                    "report_id": None, "human_action": ""})
    return out
