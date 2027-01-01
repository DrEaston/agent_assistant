"""Claude starts on a project the minute he answers its question (docs/answer_restarts_plan.md, step 1)."""

import re
from datetime import date


def start_after_answer(project, asked, answer):
    """Called by Board.answer. Never raises: a build that can't start leaves the project for the scheduled run."""
    try:
        from core.chat import routes as chat_routes
        from core.memory import store as memory_store

        from . import other_repos, routes as assistant_routes

        if non_code(project.get("description")):
            return {"started": False, "queued": False,
                    "say": "Saved. This project is marked non-code, so no software build was started."}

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
        return {"started": False, "queued": False, "say": "Saved. It's queued for the next build run."}


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _question_text(question):
    """A plain question for For you. Builds may send Studio's shape, {"question", "options", ...} (Studio #506)."""
    if isinstance(question, dict):
        text = _clean(question.get("question"), 500)
        options = [_clean(o, 80) for o in list(question.get("options") or [])[:4]
                   if isinstance(o, str) and _clean(o, 80)]
        if text and options:
            text = f"{text} Options: {'; '.join(options)}."
        return _clean(text, 500)
    return _clean(question, 500) if isinstance(question, str) else ""


def apply_reply(db, board, notify, project_id, reply, failed=False, source_build_id=None):
    """A project build's reply, applied to the project (step 2): a note on what Claude did, next actions to add or
    tick off, and who the project waits on now. reply is the reply file's "project" part:
    {"note", "add_actions": [...], "done_actions": [...], "waiting_on": "you|claude|nobody", "question", "minutes"}.
    A build that failed puts the project back to waiting on Claude's scheduled run. The user must be current."""
    reply = reply if isinstance(reply, dict) else {}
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
        if text and not db.find_recommended_action(project_id, text):
            db.add_recommended_action(project_id, text)
    question = _question_text(reply.get("question"))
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


# Studio #203 phase 4: a project whose own description says it isn't software work never gets a build from Always
# on. Its next action becomes a research task for the research lane (core/coordination/research.py) instead.
_NON_CODE = re.compile(
    r"\bnon-code\b|\bnot (?:a )?(?:studio )?build work\b|\bno (?:studio |software )?builds\b|"
    r"\b(?:do not|don't|never) (?:submit to studio or )?(?:initiate|start|launch|run) (?:any )?(?:software |studio )?builds?\b",
    re.IGNORECASE)
# An action that needs Curtis himself (his car, accounts, a purchase, a call, a measurement) stays with him: the
# research lane refuses it, so it isn't filed.
_NEEDS_HIM = re.compile(
    r"\b(buy|purchase|order|pay|book|call|phone|email|e-mail|text|message|contact|visit|drive|test drive|sign|"
    r"register|file|submit|measure|inspect|install|replace|remove|reset|unplug|plug|disassemble|take apart|"
    r"bring|take (?:it|the car)|dealer|dealership|vin|mechanic|shop appointment)\b", re.IGNORECASE)
RESEARCH_SENDER = ("claude", "always-on")


def project_description(board, project_id):
    """The project's own description ('' when it can't be read)."""
    try:
        row = board.db.get_project_by_id(project_id)
        text = dict(row).get("description") if row else ""
    except Exception:
        return ""
    return text if isinstance(text, str) else ""


def non_code(description):
    """True when a project's description says it takes no software builds ("Non-code ...", "no Studio builds",
    "do not initiate software builds", "not Studio build work")."""
    return bool(_NON_CODE.search(str(description or "")))


def needs_him(action):
    return bool(_NEEDS_HIM.search(str(action or "")))


def idle_projects(board):
    """Projects the always-on picker may start, in order ([{id, name, note}]): the ones waiting on Claude (he
    answered), then the ready ones (nobody) that have a next action. Never one waiting on him. A project whose work
    lives outside Dieter (Studio #70) is picked only when it lives in a GitHub repo with the build workflow installed
    (Studio #71): the build runs there. Others stay on Now as "Work happens on your PC"."""
    from . import other_repos

    out = []
    for p in board.panels():
        if non_code(project_description(board, p["id"])):
            continue  # Studio #203: research goes to the research lane (file_research_tasks), never a build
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


def studio_refs(text):
    """Studio report numbers a project's note or action names ("Studio #219", "report #219")."""
    from core.chat.builds import studio_refs as refs

    return refs(text)


def without_studio_work(projects, open_report_ids):
    """Studio #219 step 6: a project step that names an open Studio report is that report's work, so the picker
    leaves the project alone while the report is open, and the same work is never queued twice. Returns
    (kept, {project id: why it waits})."""
    open_ids = {int(n) for n in open_report_ids or ()}
    kept, held = [], {}
    for p in projects or ():
        named = sorted(studio_refs(p.get("note")) & open_ids)
        if named:
            held[p["id"]] = "its next step is Studio #" + ", #".join(str(n) for n in named) + "'s work"
        else:
            kept.append(p)
    return kept, held


def file_research_tasks(board, records):
    """Always on's part for non-code projects (Studio #203 phase 4): each one not waiting on him gets its next
    assistant action filed once as a research task (the dedup key is project:action, so a later sweep files nothing
    new). Actions that need him stay with him. Returns [{project_id, action, request_id, created}]. Never raises."""
    out = []
    if records is None:
        return out
    try:
        panels = board.panels()
    except Exception:
        return out
    for p in panels:
        try:
            if p.get("waiting_on") == "you" or not non_code(project_description(board, p["id"])):
                continue
            action = actionable_action(p.get("actions") or ([p.get("next")] if p.get("next") else []))
            if not action or needs_him(action["action"]):
                continue
            task, created = records.create_task(
                RESEARCH_SENDER[0], p["id"], action["action"], sender_id=RESEARCH_SENDER[1],
                context=f"Next action on project #{int(p['id'])} ({_clean(p.get('name'), 120)}), a non-code "
                        "project: research it, don't build.")
            out.append({"project_id": p["id"], "action": action["action"], "request_id": task["id"],
                        "created": created})
        except Exception as exc:
            try:
                from core import errors

                errors.record("always on (research task)", exc)
            except Exception:
                pass
    return out


def start_idle(builds, project):
    """Start one of idle_projects (never when restricted memories are unlocked). True when it started or queued."""
    from core.memory import store as memory_store

    if memory_store.UNLOCKED.get():
        return False
    return builds.start_idle_project(project["id"], project["name"], project["note"],
                                 repo=project.get("repo") or "", action_id=project.get("action_id")) in ("starting", "queued")


def manual_start_state(board, builds, project_id):
    """What the project page's Start now shows (Studio #404): {"can", "say", "build"}. A build already queued or
    going is shown as it is (its status and machine) and blocks a second one. Otherwise the project must be one
    the picker could start (an allowlisted local repository, or a GitHub repo with the build workflow), not
    non-code, and Dieter's restricted memories must be locked. Working on it is always an explicit tap."""
    from core.memory import store as memory_store

    build = builds.project_open_build(project_id)
    if build:
        where = f" on {build['machine']}" if build["machine"] else ""
        say = {"queued": "Waiting for a computer that can work in this project's repository",
               "starting": f"Starting{where}", "working": f"Running{where}"}.get(build["status"], build["status"])
        return {"can": False, "say": say + ".", "build": build}
    if non_code(project_description(board, project_id)):
        return {"can": False, "say": "This project is marked non-code, so no build is started.", "build": None}
    if memory_store.UNLOCKED.get():
        return {"can": False, "say": "Restricted memories are unlocked, so no build is started.", "build": None}
    match = next((p for p in idle_projects(board) if p["id"] == project_id), None)
    if not match:
        return {"can": False, "build": None,
                "say": "Not startable from here: it must live in an allowed local or set-up GitHub repository, "
                       "have a next action for Claude, and not be waiting on you."}
    return {"can": True, "say": "", "build": None, "project": match}


def start_now(board, builds, project_id):
    """One manual start of a project's next action. Returns {"started", "say"}; never starts a second build."""
    state = manual_start_state(board, builds, project_id)
    if not state["can"]:
        return {"started": False, "say": state["say"]}
    project = state["project"]
    status = builds.start_idle_project(project["id"], project["name"], project["note"],
                                       repo=project.get("repo") or "", action_id=project.get("action_id"))
    say = {"queued": "Queued. It runs on the first computer that has this project's repository.",
           "starting": "Started."}.get(status, f"Build {status}.")
    return {"started": status in ("starting", "queued"), "say": say}
