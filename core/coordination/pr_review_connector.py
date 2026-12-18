"""Connector tools for independent pull request reviews (Studio #224, docs/merge_risk_plan.md).

pr_review_queue lists high-risk pull requests waiting for a review; pr_review_submit records one review of one head
commit. A reviewer from the builder's provider is refused. These tools never merge, push or change code.
"""

import os
import re

import httpx

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet

from . import connector as coord
from .pr_reviews import PROVIDERS, VERDICTS, PRReviews
from .pr_provenance import resolve, verify_workflow_run
from .store import ROLES

_state = {"reviews": None}

ROLE = {"type": "string", "enum": list(ROLES), "description": "The role you act as (your sign-in decides)."}
NOT_A_MERGE = " Never merges, pushes or changes code: the automerge workflow reads the result."
REPO_API = "https://api.github.com/repos/DrEaston/agent_assistant"
GITHUB_AUTHOR_PROVIDERS = {"claude": "anthropic"}


def _rerun_ci(sha, client=httpx):
    """Re-run the latest CI for the reviewed head. False leaves the scheduled fallback available."""
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return False
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        response = client.get(f"{REPO_API}/actions/workflows/ci.yml/runs",
                              params={"head_sha": sha, "event": "pull_request", "per_page": 1},
                              headers=headers, timeout=10)
        runs = response.json().get("workflow_runs", []) if response.status_code == 200 else []
        if not runs:
            return False
        response = client.post(f"{REPO_API}/actions/runs/{runs[0]['id']}/rerun", headers=headers, timeout=10)
        return response.status_code in (201, 202)
    except Exception:  # A saved review remains valid; the scheduled recheck is the fallback.
        return False


def _head_provider(pr, head_sha, client=httpx):
    """Provider proved by GitHub's linked author account on the current exact head, never commit text."""
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return ""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        pull = client.get(f"{REPO_API}/pulls/{int(pr)}", headers=headers, timeout=10)
        if pull.status_code != 200 or str(pull.json().get("head", {}).get("sha") or "").lower() != head_sha.lower():
            return ""
        commit = client.get(f"{REPO_API}/commits/{head_sha}", headers=headers, timeout=10)
        if commit.status_code != 200:
            return ""
        login = str((commit.json().get("author") or {}).get("login") or "").lower()
        return GITHUB_AUTHOR_PROVIDERS.get(login, "")
    except Exception:
        return ""


def pr_commit_provider(pr, head_sha, client=httpx):
    """Provider from GitHub's linked author, only when the commit is actually in this pull request."""
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return ""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        wanted = str(head_sha or "").lower()
        for page in range(1, 11):
            response = client.get(f"{REPO_API}/pulls/{int(pr)}/commits",
                                  params={"per_page": 100, "page": page}, headers=headers, timeout=10)
            if response.status_code != 200:
                return ""
            commits = response.json()
            for commit in commits:
                if str(commit.get("sha") or "").lower() == wanted:
                    login = str((commit.get("author") or {}).get("login") or "").lower()
                    return GITHUB_AUTHOR_PROVIDERS.get(login, "")
            if len(commits) < 100:
                break
    except Exception:
        return ""
    return ""


def _github_json(path, client=httpx):
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    response = client.get(f"{REPO_API}{path}", headers=headers, timeout=10)
    return response.json() if response.status_code == 200 else None


def _in_main_history(sha, client=httpx):
    """Prove that a refresh merge's base parent is an ancestor of this repository's main branch."""
    data = _github_json(f"/compare/{sha}...main", client)
    return bool(data and data.get("status") in ("ahead", "identical"))


def _reconcile_chat_build(pr, head_sha, client=httpx):
    """Idempotently turn an authenticated Chat build/run link into exact-head evidence."""
    build = _reviews().chat_build(pr)
    if not build or _reviews().provenance(pr, head_sha):
        return
    lane = str(build.get("builder_lane") or "")
    provider = PROVIDERS.get(lane)
    match = re.search(r"/actions/runs/(\d+)", str(build.get("run_url") or ""))
    if not provider or not match:
        return
    run = _github_json(f"/actions/runs/{match.group(1)}", client)
    if not run:
        return
    evidence, _ = verify_workflow_run(run, provider, head_sha, pr, authenticated_build=True)
    if evidence:
        _reviews().record_provenance(pr, head_sha, provider, lane, build.get("claimed_by_worker") or "",
                                     evidence, build_id=build.get("id"))


def _author_providers(pr, head_sha, client=httpx):
    """The providers whose GitHub accounts wrote commits on this pull request at this exact head, or None when that
    can't be read (no token, GitHub error, or the head moved). Only linked author accounts count, never commit text.
    An unread answer fails closed: the review isn't recorded."""
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        pull = client.get(f"{REPO_API}/pulls/{int(pr)}", headers=headers, timeout=10)
        if pull.status_code != 200 or str(pull.json().get("head", {}).get("sha") or "").lower() != head_sha.lower():
            return None
        commits = []
        for page in range(1, 4):  # GitHub lists at most 250 commits on a pull request
            response = client.get(f"{REPO_API}/pulls/{int(pr)}/commits", params={"per_page": 100, "page": page},
                                  headers=headers, timeout=10)
            if response.status_code != 200:
                return None
            page_commits = response.json()
            commits.extend(page_commits)
            if len(page_commits) < 100:
                break
        reviews = _state.get("reviews")
        if reviews:
            _reconcile_chat_build(pr, head_sha, client)
        result = resolve(commits, reviews.provenance(pr, head_sha) if reviews else [], head_sha,
                         (lambda sha: reviews.risk(pr, sha)) if reviews else (lambda sha: None),
                         lambda sha: _in_main_history(sha, client))
        return result.providers if result.ok else None
    except Exception:
        return None


def _pr_open(pr, client=httpx):
    """True while GitHub says the pull request is open; None when its state cannot be read."""
    token = (os.getenv("DIETER_GITHUB_TOKEN") or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        response = client.get(f"{REPO_API}/pulls/{int(pr)}", headers=headers, timeout=10)
        if response.status_code != 200:
            return None
        data = response.json()
        return data.get("state") == "open" and not data.get("merged")
    except Exception:
        return None


def configure(db):
    _state["reviews"] = PRReviews(db)


def _reviews():
    if _state["reviews"] is None:
        raise ToolError("Pull request reviews aren't set up on this server.")
    return _state["reviews"]


def queue(args):
    def run():
        role = coord._acting_role(args)
        items = _reviews().drop_closed(_reviews().queue(args.get("limit") or 20), _pr_open)
        provider = PROVIDERS.get(role, "")
        waiting, others = [], 0
        for item in items:
            if role not in item["may_review"]:
                others += 1
                continue
            authors = _author_providers(item["pr"], item["head_sha"])
            if authors is None or provider in authors:  # unread/ambiguous evidence and same-provider both fail closed
                others += 1
                continue
            waiting.append(dict(item, authors_checked=authors is not None))
        return {"role": role, "waiting": waiting, "others": others}
    return coord._call(run)


def register(args):
    def run():
        role = coord._acting_role(args)
        expected_provider = PROVIDERS.get(role, "")
        run_id = args.get("workflow_run_id")
        if run_id:
            run = _github_json(f"/actions/runs/{int(run_id)}")
            evidence, refusal = verify_workflow_run(run or {}, expected_provider,
                                                    str(args.get("head_sha") or ""), args.get("pr"))
            if not evidence:
                raise ToolError(f"Builder workflow evidence was refused: {refusal}.")
            provider = expected_provider
        else:
            provider = _head_provider(args.get("pr"), args.get("head_sha"))
            evidence = {"kind": "linked_author", "url": ""}
        builder = _reviews().register_builder(args.get("pr"), args.get("head_sha"), role,
                                              args.get("worker_id") or "", args.get("report_id"), provider)
        _reviews().record_provenance(args.get("pr"), args.get("head_sha"), provider,
                                     builder.get("builder_lane"), args.get("worker_id") or "", evidence)
        return {"registered": True, "builder": builder}
    return coord._call(run)


def submit(args):
    def run():
        role = coord._acting_role(args)
        authors = _author_providers(args.get("pr"), str(args.get("head_sha") or ""))
        if authors is None:
            raise ToolError("Couldn't read who wrote this pull request's commits on GitHub (or its head moved), so "
                            "the review can't be checked as independent. Try again shortly.")
        review = _reviews().submit(args.get("pr"), args.get("head_sha"), role, args.get("verdict"),
                                   args.get("checked"), args.get("notes"), reviewer_id=args.get("worker_id") or "",
                                   author_providers=authors)
        triggered = _rerun_ci(review["head_sha"]) if review["verdict"] == "pass" else False
        return {"review": review, "ci_triggered": triggered}
    return coord._call(run)


def claim(args):
    def run():
        role = coord._acting_role(args)
        return _reviews().claim(role, args.get("worker_id"), args.get("allowance"), authors=_author_providers,
                                is_open=_pr_open)
    return coord._call(run)


def renew(args):
    def run():
        role = coord._acting_role(args)
        return {"renewed": _reviews().renew(role, args.get("pr"), args.get("head_sha"),
                                            args.get("worker_id"), args.get("lease_token"))}
    return coord._call(run)


def release(args):
    def run():
        role = coord._acting_role(args)
        return {"released": _reviews().release(role, args.get("pr"), args.get("head_sha"),
                                                args.get("worker_id"), args.get("lease_token"),
                                                args.get("error") or "", args.get("allowance"))}
    return coord._call(run)


def capacity(args):
    return coord._call(lambda: _reviews().capacity(coord._acting_role(args)))


def tools():
    return ToolSet("pr_review", [
        Tool("pr_review_register_builder", "Register a pull request's builder",
             "Register a pull request you opened outside Dieter's Chat builds, using your authenticated agent role. "
             "Call this after the risk gate records the pull request's exact head. GitHub must link that exact "
             "head's author to your provider; names, branch text, commit messages and pull-request text do not "
             "count. Authoritative Chat-build evidence cannot be overridden, and every later head must be "
             "registered separately. This never reviews or merges the pull request." + NOT_A_MERGE,
             register,
             {"role": ROLE, "pr": {"type": "integer"}, "head_sha": {"type": "string"},
              "worker_id": {"type": "string"}, "report_id": {"type": "integer"},
              "workflow_run_id": {"type": "integer"}},
             ("pr", "head_sha", "worker_id", "workflow_run_id")),
        Tool("pr_review_queue", "Pull requests waiting for review",
             "High-risk pull requests (build and routing system, saved data, money) whose latest commit has no "
             "review yet, oldest first, limited to ones you may review: never one built by your own provider."
             + NOT_A_MERGE, queue,
             {"role": ROLE, "limit": {"type": "integer"}}, read_only=True),
        Tool("pr_review_submit", "Review a pull request",
             "Record your independent review of one pull request's head commit: verdict pass or fail, what you "
             "checked and your notes. A fail holds the merge, writes why on the Studio report and tells the builder. "
             "A review only counts for that exact commit." + NOT_A_MERGE, submit,
             {"role": ROLE, "pr": {"type": "integer"}, "head_sha": {"type": "string"},
              "verdict": {"type": "string", "enum": list(VERDICTS)}, "checked": STRINGS,
              "notes": {"type": "string"}, "worker_id": {"type": "string"}},
             ("pr", "head_sha", "verdict", "checked", "notes")),
        Tool("pr_review_claim", "Claim independent review work",
             "Lease one eligible cross-provider review for 15 minutes without consuming a coding slot. The caller "
             "must provide its current allowance readback; unknown, stale, reserve-bound, or exhausted review-share "
             "readings fail closed.", claim,
             {"role": ROLE, "worker_id": {"type": "string"}, "allowance": {"type": "object"}},
             ("worker_id", "allowance")),
        Tool("pr_review_renew", "Renew a review lease",
             "Renew only the exact review task, worker and lease token currently held.", renew,
             {"role": ROLE, "pr": {"type": "integer"}, "head_sha": {"type": "string"},
              "worker_id": {"type": "string"}, "lease_token": {"type": "string"}},
             ("pr", "head_sha", "worker_id", "lease_token")),
        Tool("pr_review_release", "Release failed review work",
             "Return an owned review task to its bounded retry backoff without weakening provider or head checks.",
             release, {"role": ROLE, "pr": {"type": "integer"}, "head_sha": {"type": "string"},
                       "worker_id": {"type": "string"}, "lease_token": {"type": "string"},
                       "error": {"type": "string"}},
             ("pr", "head_sha", "worker_id", "lease_token")),
        Tool("pr_review_capacity", "Review lane capacity",
             "Show waiting work, the active provider lease, and the configured lease/share limits.", capacity,
             {"role": ROLE}, read_only=True),
    ])
