"""Reproducible security-review inventory for the standalone Studio profile."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from .app import create_app
from .auth import PilotAuth


def _mounted_routes(authenticated: bool) -> list[str]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        kwargs = {"auth": PilotAuth.local("review-owner", "x" * 32)} if authenticated else {}
        app = create_app(Path(directory) / "evidence.db", **kwargs)
        return sorted({route.path for route in app.routes})


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _tracked_checkout_clean() -> bool:
    return subprocess.run(
        ["git", "diff-index", "--quiet", "HEAD", "--"], check=False
    ).returncode == 0


def build_review_evidence() -> dict:
    """Describe the exact checkout and the profile's fail-closed boundaries."""
    return {
        "schema_version": 1,
        "commit": _git("rev-parse", "HEAD"),
        "tracked_checkout_clean": _tracked_checkout_clean(),
        "profile": "standalone-studio-local-pilot",
        "mounted_routes": {
            "authentication_disabled": _mounted_routes(False),
            "authentication_enabled": _mounted_routes(True),
        },
        "outbound_destinations": [],
        "service_identities": {
            "owner": "configured at composition time",
            "operator": "separate token configured at composition time",
            "external": [],
        },
        "secret_references": [],
        "storage": {
            "database": "caller-supplied isolated SQLite path",
            "backup": None,
        },
        "runner_capabilities": [
            "one registered canonical local disposable repository",
            "one-time signed text-edit jobs",
            "isolated per-job git worktree",
            "reviewable diff output",
        ],
        "policy_defaults": {
            "external_egress": "deny",
            "provider": "deterministic fake only",
            "provider_spend": "deny",
            "github": "deny",
            "merge": "deny",
            "deploy": "deny",
            "notifications": "record only",
        },
        "review_documents": [
            "docs/standalone_studio_plan.md",
            "docs/standalone_studio_pilot_readiness.md",
            "docs/standalone_studio_hosting_design.md",
            "docs/standalone_studio_provisioning_package.md",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    rendered = json.dumps(build_review_evidence(), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
