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
