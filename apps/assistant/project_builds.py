"""Claude starts on a project the minute he answers its question (docs/answer_restarts_plan.md, step 1)."""


def start_after_answer(project, asked, answer):
    """Called by Board.answer. Never raises: a build that can't start leaves the project for the scheduled run."""
    try:
        from core.chat import routes as chat_routes
        from core.memory import store as memory_store

        return chat_routes.builds().start_project(project["id"], project["name"], asked, answer,
                                                  unlocked=memory_store.UNLOCKED.get())
    except Exception as exc:
        try:
            from core import errors

            errors.record("assistant answer (start build)", exc)
        except Exception:
            pass
        return {"started": False, "queued": False, "say": "Saved. Claude picks it up at its next scheduled run."}


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def apply_reply(db, board, notify, project_id, reply, failed=False):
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
        db.add_note(project_id, f"Claude: {note}")
    for text in list(reply.get("done_actions") or [])[:10]:
        found = db.find_recommended_action(project_id, _clean(text, 300))
        if found:
            db.mark_recommended_action_complete(dict(found)["id"])
    for text in list(reply.get("add_actions") or [])[:10]:
        text = _clean(text, 300)
        if text and not db.find_recommended_action(project_id, text):
            db.add_recommended_action(project_id, text)
    question = _clean(reply.get("question"), 500)
    if question:
        board.ask(notify, project_id, question, reply.get("minutes"))
    elif str(reply.get("waiting_on") or "") in ("you", "claude"):
        board.set_waiting(project_id, reply["waiting_on"], _clean(reply.get("waiting_note"), 300) or "Claude's reply is in.")
    else:
        board.set_waiting(project_id, "nobody", "Claude finished a step. Ready to pick up.")
    board.report(_clean(note or "Worked on this project after his answer.", 600), project_id)


def idle_projects(board):
    """Projects the always-on picker may start, in order ([{id, name, note}]): the ones waiting on Claude (he
    answered), then the ready ones (nobody) that have a next action. Never one waiting on him, and never one whose
    work lives outside Dieter's repo (Studio #70): a build can't see it, so Now suggests a Claude Code session there."""
    out = []
    for p in board.panels():
        if p.get("away"):
            continue
        if p["waiting_on"] == "claude" or (p["waiting_on"] == "nobody" and p["open"]):
            out.append({"id": p["id"], "name": p["name"], "note": p["next"] or p["waiting_note"]})
    return out


def start_idle(builds, project):
    """Start one of idle_projects (never when restricted memories are unlocked). True when it started or queued."""
    from core.memory import store as memory_store

    if memory_store.UNLOCKED.get():
        return False
    return builds.start_idle_project(project["id"], project["name"], project["note"]) in ("starting", "queued")
