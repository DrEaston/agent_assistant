"""Held pull requests: notify Curtis, explain them, and merge them safely from Dieter."""

import os
from urllib.parse import quote

import httpx

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"
API = "https://api.github.com"


def key(number):
    return f"merge:{int(number)}"


def _headers():
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.getenv("DIETER_GITHUB_TOKEN") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request(method, path, **kwargs):
    return httpx.request(method, f"{API}/repos/{REPO}{path}", headers=_headers(), timeout=8, **kwargs)


def _plain_words(pull):
    body = str(pull.get("body") or "").strip()
    paragraphs = [paragraph.strip() for paragraph in body.split("\n\n") if paragraph.strip()]
    first = next((paragraph.replace("\n", " ") for paragraph in paragraphs
                  if not paragraph.lstrip().startswith("#")), "")
    if not first or first.lower().startswith(("studio #", "fixes #")):
        first = str(pull.get("title") or "").strip()
    what = first or "This change is waiting for your approval."
    references = []
    for text in (pull.get("title") or "", body):
        for word in str(text).replace("(", " ").replace(")", " ").split():
            cleaned = word.strip(".,:;[]")
            if cleaned.startswith("#") and cleaned[1:].isdigit() and cleaned != f"#{pull.get('number')}":
                references.append(cleaned)
    if references:
        what += f" Unblocks {', '.join(dict.fromkeys(references))}."
    return what[:500]


def post(notify, user_id, number, title, what="", minutes=None, held=False):
    url = f"/apps/issues/merges/{int(number)}" if held else f"https://github.com/{REPO}/pull/{int(number)}"
    prefix = "Held for you" if held else "Ready to merge"
    return notify.post(user_id, "studio", key(number), f"{prefix}: {title}"[:200], url=url,
                       body=(what or "Tests passed. Merge it from your phone, or tell Claude \"merge it\".")[:500],
                       kind="merge", push=True, minutes=minutes)


def held_pulls(request=_request):
    response = request("GET", "/pulls", params={"state": "open", "per_page": 100})
    if response.status_code != 200:
        return None
    return [pull for pull in response.json()
            if any(label.get("name") == "hold" for label in pull.get("labels") or [])]


def sync(notify, user_id, request=_request):
    """Post newly held PRs and close items that are no longer open and held."""
    pulls = held_pulls(request)
    if pulls is None:
        return 0
    held = {int(pull["number"]) for pull in pulls}
    posted = 0
    for pull in pulls:
        posted += bool(post(notify, user_id, pull["number"], pull.get("title") or "Pull request",
                            _plain_words(pull), minutes=3, held=True))
    for item in notify.posted(user_id):
        if (item.get("kind") == "merge" and str(item.get("url") or "").startswith("/apps/issues/merges/")
                and int(item["key"].split(":", 1)[1]) not in held):
            notify.done(user_id, item["key"])
    return posted


def pull(number, request=_request):
    response = request("GET", f"/pulls/{int(number)}")
    return response.json() if response.status_code == 200 else None


def ci_status(pull_request, request=_request):
    sha = (pull_request.get("head") or {}).get("sha")
    if not sha:
        return "pending"
    response = request("GET", f"/commits/{sha}/check-runs")
    if response.status_code != 200:
        return "pending"
    tests = [check for check in response.json().get("check_runs") or [] if check.get("name") == "tests"]
    if not tests or any(check.get("status") != "completed" for check in tests):
        return "pending"
    return "passed" if all(check.get("conclusion") == "success" for check in tests) else "failed"


def detail(number, request=_request):
    pr = pull(number, request)
    if not pr:
        return None
    pr["ci"] = ci_status(pr, request)
    pr["what"] = _plain_words(pr)
    pr["held"] = any(label.get("name") == "hold" for label in pr.get("labels") or [])
    return pr


def merge(number, request=_request):
    pr = detail(number, request)
    if not pr or pr.get("state") != "open" or not pr["held"]:
        return {"ok": False, "message": "This pull request is no longer open and held for you."}
    if pr["ci"] != "passed":
        label = "still running" if pr["ci"] == "pending" else "failing"
        return {"ok": False, "message": f"Tests are {label}, so Dieter did not merge it."}
    response = request("PUT", f"/pulls/{int(number)}/merge", json={"merge_method": "squash"})
    data = response.json()
    if response.status_code not in (200, 201) or not data.get("merged"):
        return {"ok": False, "message": data.get("message") or "GitHub did not merge it."}
    branch = ((pr.get("head") or {}).get("ref") or "").strip()
    if branch:
        request("DELETE", f"/git/refs/heads/{quote(branch, safe='')}")
    deploy = request("POST", "/actions/workflows/deploy.yml/dispatches", json={"ref": "main"})
    message = "Merged. Dieter started the deploy."
    if deploy.status_code not in (200, 201, 204):
        message = "Merged, but GitHub did not confirm that the deploy started."
    return {"ok": True, "message": message}


def _state(number):
    pr = pull(number)
    return None if not pr else ("merged" if pr.get("merged") else pr.get("state"))


def watch(notify, user_id, state=None):
    """Close old merge items whose pull request was merged or closed. Returns how many."""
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
