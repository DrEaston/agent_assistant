"""Builds in the repos his projects live in (Studio #71, steps 2 to 4).

A project with `lives_in` = github:owner/repo builds inside that repo's own GitHub Actions (the `claude-build.yml`
workflow, put there by scripts/install_claude_build.py), so its logs stay private. Dieter only dispatches it.
"""

import os
import time

import httpx

from . import repos

WORKFLOW_PATH = ".github/workflows/claude-build.yml"
_CACHE = {}  # owner/repo (lower case) -> (when, installed)
CACHE_SECONDS = 300


def repo_of(lives_in):
    """owner/repo for a github: home, else ''."""
    value = str(lives_in or "")
    return value.partition(":")[2] if value.startswith("github:") else ""


def installed(repo):
    """Does that repo have the build workflow? False when GitHub can't say (the project then says it isn't set up)."""
    key = repo.lower()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    token = os.getenv("DIETER_GITHUB_TOKEN", "").strip()
    found = False
    if token:
        try:
            r = httpx.get(f"https://api.github.com/repos/{repo}/contents/{WORKFLOW_PATH}", timeout=10,
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28"})
            found = r.status_code == 200
        except httpx.HTTPError:
            found = False
    _CACHE[key] = (time.time(), found)
    return found


def not_set_up_note(repo):
    return (f"Builds can't run in {repo} yet: its build workflow isn't installed (or Dieter's GitHub token can't see "
            "the repo). Claude installs it from his PC with scripts/install_claude_build.py.")
