"""Connector tools for independent pull request reviews (Studio #224 phase 2, docs/merge_risk_plan.md).

pr_review_queue lists high-risk pull requests waiting for a review; pr_review_submit records one review of one head
commit. A reviewer from the builder's provider is refused. These tools never merge, push or change code.
"""

from core.connector.tools import STRINGS, Tool, ToolError, ToolSet

from . import connector as coord
from .pr_reviews import VERDICTS, PRReviews
from .store import ROLES

_state = {"reviews": None}

ROLE = {"type": "string", "enum": list(ROLES), "description": "The role you act as (your sign-in decides)."}
NOT_A_MERGE = " Never merges, pushes or changes code: the automerge workflow reads the result."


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


def submit(args):
    def run():
        role = coord._acting_role(args)
        review = _reviews().submit(args.get("pr"), args.get("head_sha"), role, args.get("verdict"),
                                   args.get("checked"), args.get("notes"), reviewer_id=args.get("worker_id") or "")
        return {"review": review}
    return coord._call(run)


def tools():
    return ToolSet("pr_review", [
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
