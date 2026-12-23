"""Pair a local official Codex client with Ask Deeter's read-only route."""

import argparse
import json
import os
import sys
import time
import urllib.request

from local_conversation_worker import TransportError, run_turn


def post(base, path, token, body=None):
    request = urllib.request.Request(
        base.rstrip("/") + path,
        data=json.dumps(body or {}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def work_once(base, token, model, evidence, codex_path=""):
    post(base, "/ask/api/companion/heartbeat", token, {"models": [model], "evidence": evidence})
    job = post(base, "/ask/api/companion/claim", token).get("job")
    if not job:
        return False
    try:
        command = [codex_path, "app-server"] if codex_path else None
        result = run_turn(job["messages"], expected_model=job["model"], timeout=75, command=command)
        payload = {"provider": job["provider"], "model": result.model, "text": result.text,
                   "input_units": result.input_units, "output_units": result.output_units,
                   "latency_ms": result.latency_ms, "tools_used": False}
    except TransportError as exc:
        # TransportError messages are fixed strings and carry no prompt or account data.
        print(f"Codex subscription turn failed: {exc}", file=sys.stderr, flush=True)
        payload = {"provider": job["provider"], "model": job["model"],
                   "failure": "codex_timeout" if "timeout" in str(exc) else "codex_failed"}
    post(base, f"/ask/api/companion/{job['id']}/complete", token, payload)
    return True


def main():
    parser = argparse.ArgumentParser(description="Run the paired Ask Deeter subscription companion.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--token", default=os.environ.get("DIETER_DEVICE_TOKEN", ""),
                        help="Device token (defaults to DIETER_DEVICE_TOKEN).")
    parser.add_argument("--model", required=True)
    parser.add_argument("--billing-evidence", required=True)
    parser.add_argument("--codex-path", default="", help="Path to the signed-in official Codex executable.")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not args.token:
        parser.error("a device token is required")
    while True:
        work_once(args.url, args.token, args.model, args.billing_evidence, args.codex_path)
        if args.once:
            return
        time.sleep(2)


if __name__ == "__main__":
    main()
