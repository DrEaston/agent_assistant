"""Claude starts on a project the minute he answers its question (docs/answer_restarts_plan.md, step 1)."""

import re
from datetime import date


def start_after_answer(project, asked, answer):
    """Called by Board.answer. Never raises: a build that can't start leaves the project for the scheduled run."""
    try:
        from core.chat import routes as chat_routes
        from core.executive import store as executive
        from core.memory import store as memory_store

        from . import other_repos, routes as assistant_routes

        executive.record_approval(assistant_routes._db(), "project", project["id"], "answered")

        try:
            repo = other_repos.repo_of(assistant_routes.repo_store().lives_in(project["id"]))
        except Exception:
            repo = ""  # can't tell where it lives: build here as before
        if repo and not other_repos.installed(repo):
            assistant_routes._db().add_note(project["id"], other_repos.not_set_up_note(repo))
            return {"started": False, "queued": False,
                    "say": "Saved. Builds aren't set up in that project's repo yet, so I left a note on the project."}
        return chat_routes.builds().start_project(project["id"], project["name"], asked, answer,
                                                  unlocked=memory_store.UNLOCKED.get(), repo=repo)
    except Exception as exc:
        try:
            from core import errors

            errors.record("assistant answer (start build)", exc)
        except Exception:
            pass
        return {"started": False, "queued": False, "say": "Saved. Claude picks it up at its next scheduled run."}


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


_KEEP_ACTION = re.compile(r"\bkeep\s+(?:recommended\s+)?action\s+#?(\d+)\s+open\b", re.IGNORECASE)


def _is_action_wrapper(db, project_id, text):
    """Do not turn a stable validation action into a fresh meta-action every run."""
    match = _KEEP_ACTION.search(text)
    if not match:
        return False
    row = db.get_recommended_action(int(match.group(1)))
    return bool(row and int(dict(row).get("project_id") or 0) == int(project_id))


def _log_outcome(db, project_id, reply, failed):
    """Close the decision log row for this project (core/executive). Never raises."""
    try:
        from core.executive import store as executive

        if failed:
            outcome, blocker = "failed", "build didn't finish"
        elif _clean(reply.get("question"), 500):
            outcome, blocker = "asked", _clean(reply.get("question"), 200)
        else:
            outcome, blocker = "finished", ""
        executive.record_outcome(db, "project", project_id, outcome, blocker)
    except Exception:
        pass


def apply_reply(db, board, notify, project_id, reply, failed=False, source_build_id=None):
    """A project build's reply, applied to the project (step 2): a note on what Claude did, next actions to add or
    tick off, and who the project waits on now. reply is the reply file's "project" part:
    {"note", "add_actions": [...], "done_actions": [...], "waiting_on": "you|claude|nobody", "question", "minutes"}.
    A build that failed puts the project back to waiting on Claude's scheduled run. The user must be current."""
    reply = reply if isinstance(reply, dict) else {}
    _log_outcome(db, project_id, reply, failed)
    if failed:
        board.set_waiting(project_id, "claude", "A build didn't finish; Claude picks it up at its next scheduled run.")
        return
    note = _clean(reply.get("note"), 1500)
    if note:
        db.add_note(project_id, f"Claude: {note}", source_build_id=source_build_id)
    for text in list(reply.get("done_actions") or [])[:10]:
        found = db.find_recommended_action(project_id, _clean(text, 300))
        if found:
            db.mark_recommended_action_complete(dict(found)["id"])
    for text in list(reply.get("add_actions") or [])[:10]:
        text = _clean(text, 300)
        if text and not _is_action_wrapper(db, project_id, text) and not db.find_recommended_action(project_id, text):
            db.add_recommended_action(project_id, text)
    question = _clean(reply.get("question"), 500)
    if question:
        board.ask(notify, project_id, question, reply.get("minutes"))
    elif str(reply.get("waiting_on") or "") == "you":
        actions = [_clean(text, 300) for text in list(reply.get("add_actions") or [])[:10] if _clean(text, 300)]
        handoff = _clean(reply.get("waiting_note"), 300) or (actions[0] if actions else "")
        board.handoff(notify, project_id, handoff or "Open this project for your next step.", reply.get("minutes"))
    elif str(reply.get("waiting_on") or "") == "claude":
        board.set_waiting(project_id, "claude", _clean(reply.get("waiting_note"), 300) or "Claude's reply is in.")
    else:
        board.set_waiting(project_id, "nobody", "Claude finished a step. Ready to pick up.")
    board.report(_clean(note or "Worked on this project after his answer.", 600), project_id)


_DATED_RECHECK = re.compile(
    r"\b(recheck|check again|follow up|revisit|review again)\b.*\b("
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"today|tomorrow|next week|next month|early|late|\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_HUMAN_ONLY = re.compile(r"\b(curtis(?:'s)?|myself|i need to|i should|i will)\b", re.IGNORECASE)


def actionable_action(actions, today=None):
    """First action an assistant can do now, including its stable identity.

    Explicit metadata wins. Legacy rows keep the Studio #138 wording fallback so the additive migration does not
    make old personal reminders eligible merely because their new columns start blank.
    """
    today = today or date.today().isoformat()
    for action in actions or ():
        item = dict(action) if isinstance(action, dict) else {"action": action}
        text = str(item.get("action") or "").strip()
        owner = str(item.get("owner") or "").strip().lower()
        not_before = str(item.get("not_before") or "").strip()[:10]
        if owner in {"human", "curtis", "user"} or (not_before and not_before > today):
            continue
        if not owner and (_DATED_RECHECK.search(text) or _HUMAN_ONLY.search(text)):
            continue
        if text:
            return {"id": item.get("id"), "action": text}
    return None


def idle_projects(board):
    """Projects the always-on picker may start, in order ([{id, name, note}]): the ones waiting on Claude (he
    answered), then the ready ones (nobody) that have a next action. Never one waiting on him. A project whose work
    lives outside Dieter (Studio #70) is picked only when it lives in a GitHub repo with the build workflow installed
    (Studio #71): the build runs there. Others stay on Now as "Work happens on your PC"."""
    from . import other_repos

    out = []
    for p in board.panels():
        repo = ""
        if str(p.get("lives_in") or "").startswith("local:"):
            if p["lives_in"].partition(":")[2].lower() not in {
                    "dieter-research", "calcium-explorer", "residency-study"}:
                continue
            repo = ""
        elif p.get("away"):
            repo = other_repos.repo_of(p.get("lives_in"))
            if not repo or not other_repos.installed(repo):
                continue
        action = actionable_action(p.get("actions") or ([p.get("next")] if p.get("next") else []))
        if p["waiting_on"] == "claude" or (p["waiting_on"] == "nobody" and action):
            out.append({"id": p["id"], "name": p["name"],
                        "note": action["action"] if action else p["waiting_note"],
                        "action_id": action.get("id") if action else None, "repo": repo,
                        "lives_in": p.get("lives_in") or "dieter", "waiting": p["waiting_on"]})
    return out


def start_idle(builds, project):
    """Start one of idle_projects (never when restricted memories are unlocked). True when it started or queued."""
    from core.memory import store as memory_store

    if memory_store.UNLOCKED.get():
        return False
    return builds.start_idle_project(project["id"], project["name"], project["note"],
                                 repo=project.get("repo") or "", action_id=project.get("action_id")) in ("starting", "queued")
