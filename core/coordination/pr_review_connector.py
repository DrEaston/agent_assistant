"""Connector tools for independent pull request reviews (Studio #224, docs/merge_risk_plan.md).

pr_review_queue lists high-risk pull requests waiting for a review; pr_review_submit records one review of one head
commit. A reviewer from the builder's provider is refused. These tools never merge, push or change code.
"""

import os

import httpx

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet

from . import connector as coord
from .pr_reviews import VERDICTS, PRReviews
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


def configure(db):
    _state["reviews"] = PRReviews(db)


def _reviews():
    if _state["reviews"] is None:
        raise ToolError("Pull request reviews aren't set up on this server.")
    return _state["reviews"]


def queue(args):
    def run():
        role = coord._acting_role(args)
        items = _reviews().queue(args.get("limit") or 20)
        return {"role": role, "waiting": [item for item in items if role in item["may_review"]],
                "others": len([item for item in items if role not in item["may_review"]])}
    return coord._call(run)


def register(args):
    def run():
        role = coord._acting_role(args)
        provider = _head_provider(args.get("pr"), args.get("head_sha"))
        builder = _reviews().register_builder(args.get("pr"), args.get("head_sha"), role,
                                              args.get("worker_id") or "", args.get("report_id"), provider)
        return {"registered": True, "builder": builder}
    return coord._call(run)


def submit(args):
    def run():
        role = coord._acting_role(args)
        review = _reviews().submit(args.get("pr"), args.get("head_sha"), role, args.get("verdict"),
                                   args.get("checked"), args.get("notes"), reviewer_id=args.get("worker_id") or "")
        triggered = _rerun_ci(review["head_sha"]) if review["verdict"] == "pass" else False
        return {"review": review, "ci_triggered": triggered}
    return coord._call(run)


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
              "worker_id": {"type": "string"}, "report_id": {"type": "integer"}},
             ("pr", "head_sha", "worker_id")),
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
    ])
