"""Flag open pull requests that actually conflict with main.

Run by .github/workflows/refresh-prs.yml. Never pushes bot merge commits onto open PRs
(eager update-branch runs created 15-21 bot commits per PR and re-triggered CI on every push).
Instead, only conflicted (DIRTY) PRs get the `needs-refresh` label and one note; clean PRs
have any stale `needs-refresh` label cleared. Never modifies a fork's pull request.
"""

import json
import subprocess

LABEL = "needs-refresh"
CONFLICT_NOTE = (
    "Main moved and this branch now conflicts with it. Merge `origin/main` into the "
    "branch, resolve the conflict, run the tests and push."
)


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    return result.returncode, result.stdout


def plan(pull):
    """What to do with one pull request: flag-conflict, clear, or skip."""
    if pull.get("isCrossRepository"):
        return "skip"
    state = (pull.get("mergeStateStatus") or "").upper()
    flagged = any(label.get("name") == LABEL for label in pull.get("labels", []))
    if state == "DIRTY":
        return "flag-conflict"
    if state in ("UNKNOWN", ""):
        return "skip"
    return "clear" if flagged else "skip"


def refresh(pulls, run=gh, **_unused):
    """Apply plan() to each pull request; returns {number: action taken}."""
    done = {}
    for pull in pulls:
        number = str(pull["number"])
        action = plan(pull)
        flagged = any(label.get("name") == LABEL for label in pull.get("labels", []))
        if action == "flag-conflict" and not flagged:
            run("pr", "edit", number, "--add-label", LABEL)
            run("pr", "comment", number, "--body", CONFLICT_NOTE)
        elif action == "clear":
            run("pr", "edit", number, "--remove-label", LABEL)
        if action != "skip":
            done[number] = action
    return done


def main():
    code, out = gh(
        "pr", "list", "--state", "open", "--limit", "100",
        "--json", "number,headRefName,headRefOid,baseRefName,isCrossRepository,mergeStateStatus,labels",
    )
    if code != 0:
        raise SystemExit("could not list pull requests")
    done = refresh(json.loads(out or "[]"))
    for number, action in sorted(done.items(), key=lambda item: int(item[0])):
        print(f"#{number}: {action}")
    if not done:
        print("Nothing to refresh.")


if __name__ == "__main__":
    main()
