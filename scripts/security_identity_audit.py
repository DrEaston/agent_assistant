"""Redacted PC identity audit and synthetic worker-containment drill.

This script intentionally reports only booleans, counts, and fixed status strings. It
never prints credential values, account names, repository names, paths, or IAM data.
It is read-only: the revocation drill uses invented in-memory workers.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security.permissions import PermissionBroker, PermissionPolicy, PermissionRule


def _authenticated(executable, command):
    try:
        if command == "gh":
            args = [executable, "auth", "status"]
            result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=15, check=False)
            return result.returncode == 0
        else:
            # Ask only for the fixed status word; never read or print the account identity.
            args = [executable, "auth", "list", "--filter=status:ACTIVE", "--format=value(status)"]
            result = subprocess.run(args, capture_output=True, text=True, timeout=15, check=False)
            return result.returncode == 0 and any(value in {"*", "ACTIVE"}
                                                  for value in result.stdout.split())
    except (OSError, subprocess.TimeoutExpired):
        return False


def _broad_write_acl_count(worker_home):
    if os.name != "nt" or not worker_home.exists():
        return None
    escaped = str(worker_home).replace("'", "''")
    script = (
        f"$a=Get-Acl -LiteralPath '{escaped}'; "
        "$n=@($a.Access|?{$_.IdentityReference.Value -match "
        "'Everyone|BUILTIN\\\\Users|Authenticated Users' -and "
        "$_.FileSystemRights.ToString() -match 'Write|Modify|FullControl'}).Count; "
        "[Console]::Write($n)"
    )
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=10, check=False)
        return int(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def redacted_inventory(worker_home, environ=None, which=shutil.which, auth_probe=_authenticated):
    environ = environ if environ is not None else os.environ
    gh_path = which("gh")
    gcloud_path = which("gcloud")
    return {
        "worker_home_present": worker_home.exists(),
        "worker_home_broad_write_acl_count": _broad_write_acl_count(worker_home),
        "build_credential_configured": bool(environ.get("DIETER_BUILD_TOKEN")),
        "connector_credential_configured": bool(environ.get("DIETER_DEVICE_TOKEN")),
        "github_cli_available": bool(gh_path),
        "github_cli_authenticated": bool(gh_path) and auth_probe(gh_path, "gh"),
        "cloud_cli_available": bool(gcloud_path),
        "cloud_cli_authenticated": bool(gcloud_path) and auth_probe(gcloud_path, "gcloud"),
    }


def synthetic_revocation_drill():
    rule = PermissionRule("worker", "build:own", "continue")
    policy = PermissionPolicy.create("drill", [rule])
    broker = PermissionBroker(policy, policy, clock=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc))
    broker.revoke_worker("mock-compromised", actor="mock-controller", reason="synthetic drill")
    stopped = broker.authorize(role="worker", subject_id="mock-a", worker_id="mock-compromised",
                               resource="build:own", action="continue")
    unaffected = broker.authorize(role="worker", subject_id="mock-b", worker_id="mock-healthy",
                                  resource="build:own", action="continue")
    return {
        "compromised_worker_denied": not stopped.allowed,
        "unrelated_lane_continues": unaffected.allowed,
        "audit_events_recorded": len(broker.events),
    }


def main():
    parser = argparse.ArgumentParser(description="Run the redacted Studio #246 identity audit")
    parser.add_argument("--worker-home", type=Path,
                        default=Path(os.environ.get("DIETER_WORKER_HOME") or
                                     Path(os.environ.get("LOCALAPPDATA", ".")) / "Dieter"))
    args = parser.parse_args()
    print(json.dumps({"inventory": redacted_inventory(args.worker_home),
                      "revocation_drill": synthetic_revocation_drill()}, sort_keys=True))


if __name__ == "__main__":
    main()
