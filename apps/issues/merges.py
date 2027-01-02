"""Held pull requests: notify Curtis, explain them, and merge them safely from Dieter."""

import os
import time
from urllib.parse import quote

import httpx

REPO = os.getenv("DIETER_GITHUB_REPO") or "DrEaston/agent_assistant"
API = "https://api.github.com"
# Held for Curtis: only the safety workflows (deploy, undo, automerge), matching automerge.yml's BUILD_SYSTEM.
# Other build-system changes merge themselves once ci passes (Curtis, Dec 8).
BUILD_SYSTEM_PREFIXES = ()
BUILD_SYSTEM_FILES = {".github/workflows/deploy.yml", ".github/workflows/undo.yml",
                      ".github/workflows/automerge.yml"}


def key(number, repo=REPO):
    return (f"merge:{int(number)}" if repo.lower() == REPO.lower()
            else f"merge:{repo.lower()}:{int(number)}")


def _headers():
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.getenv("DIETER_GITHUB_TOKEN") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request(method, path, repo=REPO, timeout=8, **kwargs):
    return httpx.request(method, f"{API}/repos/{repo}{path}", headers=_headers(), timeout=timeout, **kwargs)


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


def post(notify, user_id, number, title, what="", minutes=None, held=False, repo=REPO, project=""):
    external = repo.lower() != REPO.lower()
    if external:
        url = f"/apps/issues/merges/{int(number)}?repo={quote(repo, safe='')}"
    elif held:
        url = f"/apps/issues/merges/{int(number)}"
    else:
        url = f"https://github.com/{repo}/pull/{int(number)}"
    prefix = "Held for you" if held else "Ready to merge"
    body = what or "Tests passed. Merge it from your phone, or tell Claude \"merge it\"."
    if external:
        body = f"{project + ' waits on this. ' if project else ''}{what or 'No tests in this repo.'}"
    return notify.post(user_id, "studio", key(number, repo), f"{prefix}: {title}"[:200], url=url,
                       body=body[:500],
                       kind="merge", push=True, minutes=minutes)


def post_ready(notify, user_id, number, title, what="", minutes=None, repo=REPO, project="", request=_request):
    """Post an agent's ready notice only when the merge gate says Curtis may merge it himself.

    Dieter's own repository labels every pull request before it can merge.  A missing label means the risk check has
    not finished yet; risk-high means automerge, not Curtis, must wait for and verify the independent review.
    External repositories do not use Dieter's merge gate and keep their existing manual-ready behavior.
    """
    if repo.lower() == REPO.lower():
        pr = pull(number, request=request, repo=repo)
        labels = {str(label.get("name") or "") for label in (pr or {}).get("labels") or []}
        risk = labels & {"risk-low", "risk-normal", "risk-high"}
        if (not pr or pr.get("state") != "open" or pr.get("draft")
                or pr.get("mergeable") is not True
                or risk not in ({"risk-low"}, {"risk-normal"})):
            return False
    return bool(post(notify, user_id, number, title, what, minutes, repo=repo, project=project))


def held_pulls(request=_request):
    response = request("GET", "/pulls", params={"state": "open", "per_page": 100})
    if response.status_code != 200:
        return None
    return [pull for pull in response.json()
            if any(label.get("name") == "hold" for label in pull.get("labels") or [])]


def _build_system_file(path):
    return path in BUILD_SYSTEM_FILES


def sync_pull(notify, user_id, number, request=_request):
    """Post one just-finished build immediately, before automerge has time to add hold."""
    pr = pull(number, request)
    if not pr or pr.get("state") != "open":
        return 0
    held = any(label.get("name") == "hold" for label in pr.get("labels") or [])
    if not held:
        response = request("GET", f"/pulls/{int(number)}/files", params={"per_page": 100})
        held = response.status_code == 200 and any(
            _build_system_file(str(item.get("filename") or "")) for item in response.json())
    if not held:
        return 0
    return bool(post(notify, user_id, pr["number"], pr.get("title") or "Pull request",
                     _plain_words(pr), minutes=3, held=True, repo=REPO))


def github_evidence(kind, value, number=None, request=_request, *, merge_sha=None):
    """Read only for an outstanding notification, on the existing merge refresh or an explicit dismissal."""
    import re
    from datetime import datetime

    try:
        if kind in ("merge", "review-finished"):
            repo = REPO if value == "dieter" else value.removeprefix("github:")
            if value.startswith("local:"):
                # Local projects use the same owner and repository name as the build worker.
                repo = REPO.split("/")[0] + "/" + value.removeprefix("local:")
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo:
                return False
            state = _state(number, repo, request)
            return state == "merged" or (kind == "review-finished" and state == "closed")
        if kind == "deploy" and value:
            response = request("GET", "/actions/workflows/deploy.yml/runs",
                               params={"branch": "main", "status": "success", "per_page": 1})
            if response.status_code == 200:
                for run in response.json()["workflow_runs"]:
                    if run.get("head_branch") != "main" or run.get("conclusion") != "success":
                        continue
                    if datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")).timestamp() <= value:
                        continue
                    if merge_sha is None:
                        return True
                    head = run.get("head_sha", "")
                    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (merge_sha, head)):
                        return False
                    if head == merge_sha:
                        return True
                    # A later deploy may include several merges. An unrelated green run is insufficient.
                    compare = request("GET", f"/compare/{merge_sha}...{head}")
                    return compare.status_code == 200 and compare.json().get("status") == "ahead"
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        pass
    return False


def sync(notify, user_id, request=_request):
    """Post newly held PRs and close items that are no longer open and held."""
    if hasattr(notify, "reconcile_open"):
        from functools import lru_cache, partial
        notify.reconcile_open(user_id, github=lru_cache(None)(partial(github_evidence, request=request)))
    pulls = held_pulls(request)
    if pulls is None:
        return 0
    held = {int(pull["number"]) for pull in pulls}
    posted = 0
    for pull in pulls:
        posted += bool(post(notify, user_id, pull["number"], pull.get("title") or "Pull request",
                            _plain_words(pull), minutes=3, held=True, repo=REPO))
    # Ready-to-merge notifications are not limited to held safety-workflow PRs. Reconcile every merge item here,
    # on both the hourly tick and the page refresh, so an ordinary PR that automerge finished does not stay open.
    watch(notify, user_id, state=lambda number, repo: _state(number, repo, request))
    for item in notify.posted(user_id):
        if (item.get("kind") == "merge" and str(item.get("url") or "").startswith("/apps/issues/merges/")
                and item["key"].count(":") == 1 and int(item["key"].rsplit(":", 1)[1]) not in held):
            notify.done(user_id, item["key"])
    return posted


def pull(number, request=_request, repo=REPO):
    response = request("GET", f"/pulls/{int(number)}", repo=repo)
    return response.json() if response.status_code == 200 else None


def ci_status(pull_request, request=_request, retry=False):
    sha = (pull_request.get("head") or {}).get("sha")
    if not sha:
        return "pending"
    response = request("GET", "/actions/runs", params={"event": "pull_request", "head_sha": sha,
                                                        "per_page": 100})
    if response.status_code != 200:
        return "pending"
    runs = [run for run in response.json().get("workflow_runs") or []
            if run.get("name") == "ci" and run.get("head_sha") == sha]
    if not runs:
        return "pending"
    latest = max(runs, key=lambda run: (str(run.get("created_at") or ""), int(run.get("id") or 0)))
    if latest.get("status") != "completed":
        return "pending"
    if latest.get("conclusion") == "success":
        return "passed"
    if retry and latest.get("id"):
        retried = request("POST", f"/actions/runs/{int(latest['id'])}/rerun")
        if retried.status_code in (200, 201, 202, 204):
            return "retrying"
    return "failed"


def detail(number, request=_request, repo=REPO):
    pr = pull(number, request, repo)
    if not pr:
        return None
    pr["ci"] = ci_status(pr, request, retry=True) if repo.lower() == REPO.lower() and pr.get("state") == "open" else "none"
    pr["what"] = _plain_words(pr)
    pr["held"] = any(label.get("name") == "hold" for label in pr.get("labels") or [])
    pr["repo"] = repo
    pr["external"] = repo.lower() != REPO.lower()
    return pr


def merge(number, request=None, repo=REPO):
    if request is not None:
        return _merge(number, request, repo)
    # Keep one GitHub connection for the fresh checks, merge and follow-up calls.
    with httpx.Client(headers=_headers(), timeout=8) as client:
        def send(method, path, repo=REPO, **kwargs):
            return client.request(method, f"{API}/repos/{repo}{path}", **kwargs)

        return _merge(number, send, repo)


def _deploy_exists(merge_sha, request, repo):
    """Give GitHub a moment to list the push run before falling back to a dispatch."""
    if not merge_sha:
        return False
    try:
        for attempt in range(2):
            if attempt:
                time.sleep(1)
            response = request("GET", "/actions/workflows/deploy.yml/runs", repo=repo, timeout=2,
                               params={"branch": "main", "head_sha": merge_sha, "per_page": 1})
            if response.status_code != 200:
                return False
            if any(run["head_sha"] == merge_sha for run in response.json()["workflow_runs"]):
                return True
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return False
    return False


def _merge(number, request, repo):
    pr = detail(number, request, repo)
    if not pr or pr.get("state") != "open" or (not pr["external"] and not pr["held"]):
        return {"ok": False, "message": "This pull request is no longer open and held for you."}
    if not pr["external"] and pr["ci"] != "passed":
        return {"ok": False, "message": "Tests haven't passed, so Dieter did not merge it."}
    response = request("PUT", f"/pulls/{int(number)}/merge", repo=repo, json={"merge_method": "squash"})
    data = response.json()
    if response.status_code not in (200, 201) or not data.get("merged"):
        return {"ok": False, "message": data.get("message") or "GitHub did not merge it."}
    branch = ((pr.get("head") or {}).get("ref") or "").strip()
    if branch:
        request("DELETE", f"/git/refs/heads/{quote(branch, safe='')}", repo=repo)
    message = "Merged. The project can move again."
    if not pr["external"]:
        merge_sha = (data.get("sha") or "").strip()
        message = "Merged. Dieter started the deploy."
        if not _deploy_exists(merge_sha, request, repo):
            deploy = request("POST", "/actions/workflows/deploy.yml/dispatches", repo=repo,
                             json={"ref": "main", "inputs": {"skip_eligible": "true"}})
            if deploy.status_code not in (200, 201, 204):
                message = "Merged, but GitHub did not confirm that the deploy started."
    return {"ok": True, "message": message}


def _state(number, repo=REPO, request=_request):
    pr = pull(number, request=request, repo=repo)
    if not pr:
        return None
    if pr.get("merged"):
        return "merged"
    if (repo.lower() == REPO.lower() and pr.get("state") == "open"
            and (pr.get("draft") or pr.get("mergeable") is False)):
        return "ineligible"
    return pr.get("state")


def watch(notify, user_id, state=None):
    """Close old merge items whose pull request was merged or closed. Returns how many."""
    state = state or _state
    closed = 0
    for item in notify.posted(user_id):
        if item.get("kind") != "merge":
            continue
        parts = item["key"].split(":")
        repo, number = (parts[1], parts[2]) if len(parts) == 3 else (REPO, parts[-1])
        try:
            status = state(number, repo)
        except TypeError:  # older injected test/state callbacks accepted only the number
            status = state(number)
        held_page = str(item.get("url") or "").startswith("/apps/issues/merges/")
        if status in ("merged", "closed") or (status == "ineligible" and not held_page):
            if status == "merged" and repo.lower() == REPO.lower() and hasattr(notify, "db"):
                from . import routes
                routes.reconcile_merges(notify.db, user_id, {int(number)}, clear_cards=False)
            notify.done(user_id, item["key"])
            closed += 1
    return closed
