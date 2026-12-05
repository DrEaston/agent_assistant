"""'Ready to merge' (docs/notifications_plan.md, step 5): when one of Claude Code's changes passes its tests, Claude
posts it to For you (studio_ready_to_merge) with a push. The hourly clock asks GitHub whether it's been merged or
closed, and takes it off the list when it has. The repository is public, so no GitHub key is needed.
"""

import os

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"


def key(number):
    return f"merge:{int(number)}"


def post(notify, user_id, number, title, what="", minutes=None):
    url = f"https://github.com/{REPO}/pull/{int(number)}"
    return notify.post(user_id, "studio", key(number), f"Ready to merge: {title}"[:200], url=url,
                       body=(what or "Tests passed. Merge it from your phone, or tell Claude \"merge it\".")[:500],
                       kind="merge", push=True, minutes=minutes)


def _state(number):
    import httpx

    r = httpx.get(f"https://api.github.com/repos/{REPO}/pulls/{int(number)}", timeout=3,
                  headers={"Accept": "application/vnd.github+json"})
    if r.status_code != 200:
        return None
    data = r.json()
    return "merged" if data.get("merged") else data.get("state")


def watch(notify, user_id, state=None):
    """Close 'Ready to merge' items whose pull request was merged or closed. Returns how many."""
    state = state or _state
    closed = 0
    for item in notify.posted(user_id):
        if item.get("kind") != "merge":
            continue
        number = item["key"].split(":", 1)[1]
        if state(number) in ("merged", "closed"):
            notify.done(user_id, item["key"])
            closed += 1
    return closed
