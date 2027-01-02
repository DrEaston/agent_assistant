"""Decide whether a completed main build needs a Cloud Run deployment."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import PurePosixPath


ZERO_SHA = "0" * 40


def is_non_deploy_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lstrip("./")
    parts = PurePosixPath(normalized).parts
    return (
        bool(parts)
        and (parts[0] in {"docs", "tests"} or normalized.lower().endswith(".md"))
    )


def deployment_decision(
    event_name: str,
    deployed_sha: str,
    changed_paths: list[str] | None,
    *,
    skip_eligible: bool | None = None,
) -> tuple[bool, str]:
    if skip_eligible is None:
        skip_eligible = event_name == "push"
    if not skip_eligible:
        return True, f"{event_name or 'unknown'} runs deploy fail-safe"
    if not deployed_sha or deployed_sha == ZERO_SHA or changed_paths is None:
        return True, "live commit could not be determined; deploying fail-safe"
    deploy_paths = [path for path in changed_paths if not is_non_deploy_path(path)]
    if deploy_paths:
        return True, f"application or workflow files changed ({deploy_paths[0]})"
    return False, "only docs, tests, or Markdown files changed"


def changed_paths(deployed_sha: str, sha: str) -> list[str] | None:
    exists = subprocess.run(
        ["git", "cat-file", "-e", f"{deployed_sha}^{{commit}}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if exists.returncode != 0:
        return None
    result = subprocess.run(
        ["git", "diff", "--name-only", deployed_sha, sha],
        capture_output=True,
        text=True,
        check=True,
    )
    return [path for path in result.stdout.splitlines() if path]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--skip-eligible", choices=("true", "false"), default="false")
    parser.add_argument("--deployed-sha", default="")
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()

    skip_eligible = args.skip_eligible == "true"
    # Cloud Run labels use the first 12 characters of GITHUB_SHA.
    if (skip_eligible and len(args.sha) == 40 and args.sha != ZERO_SHA
            and args.deployed_sha in (args.sha, args.sha[:12])):
        deploy, reason = False, "commit already live"
    else:
        paths = (
            changed_paths(args.deployed_sha, args.sha)
            if skip_eligible and args.deployed_sha and args.deployed_sha != ZERO_SHA
            else None
        )
        deploy, reason = deployment_decision(
            args.event, args.deployed_sha, paths, skip_eligible=skip_eligible
        )
    print(f"Cloud Run deploy: {'yes' if deploy else 'no'} — {reason}")
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"deploy={'true' if deploy else 'false'}\n")
            output.write(f"reason={reason}\n")


if __name__ == "__main__":
    main()
