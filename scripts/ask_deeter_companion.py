"""Pair a local official Codex client with Ask Deeter's read-only route."""

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

from local_conversation_worker import TransportError, WarmCodex, run_turn


def post(base, path, token, body=None, *, timeout=30):
    request = urllib.request.Request(
        base.rstrip("/") + path,
        data=json.dumps(body or {}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


ACTIVE_POLL_SECONDS = 2.0
IDLE_POLL_SECONDS = 5.0
ACTIVE_WINDOW_SECONDS = 300.0


def _poll_delay(last_job_at, *, now=None, poll_seconds=None):
    """Return client-side sleep between short polls so Cloud Run stays idle between checks."""
    if poll_seconds is not None:
        return max(0.5, float(poll_seconds))
    current = time.monotonic() if now is None else now
    if last_job_at is not None and (current - last_job_at) < ACTIVE_WINDOW_SECONDS:
        return ACTIVE_POLL_SECONDS
    return IDLE_POLL_SECONDS


def work_once(base, token, model, evidence, codex_path="", *, warm=None, research=None, lab=None,
              clearance=None):
    cycle_started = time.monotonic()
    body = {"models": [model], "evidence": evidence, "wait_seconds": 0}
    if research is not None:
        body.update(research_version=1, research=research.copy())
    if lab is not None:
        body.update(lab=lab.take(), lab_version=2)
    if clearance is not None:
        check = clearance.request()
        if check:
            body["research_check"] = check
    accepted = None
    try:
        response = post(base, "/ask/api/companion/wait", token, body, timeout=15)
        if (clearance is not None and "job" in response and response["job"] is None
                and ("lab" not in response or response["lab"] == {"version": 2})):
            reply_key = ("research_recorded" if "outcome" in check else
                         "research_registered" if "register" in check else "research_accepted")
            accepted = response.get(reply_key)
    finally:
        if clearance is not None:
            clearance.receive(accepted)
    if lab is not None:
        lab.step(response.get("lab"))
    job = response.get("job")
    if research is not None:
        research.clear()
        if not job and response.get("research_probe"):
            from research_probe import sample
            research.update(sample(response["research_probe"]))
    wait_post_ms = round((time.monotonic() - cycle_started) * 1000)
    if not job:
        return False
    endpoint = f"/ask/api/companion/{job['id']}/complete"
    identity = {"provider": job["provider"], "model": job["model"]}
    preview = ""
    changed = threading.Event()
    finished = threading.Event()

    def stream(delta):
        nonlocal preview
        preview += delta
        changed.set()

    def publish():
        while not finished.is_set():
            changed.wait()
            changed.clear()
            if finished.is_set():
                return
            try:
                post(base, endpoint, token, {**identity, "preview": preview}, timeout=2)
            except OSError:
                # A preview is best-effort; never stall Codex or its final reply.
                pass
            finished.wait(0.35)

    streaming = bool(job.get("stream"))
    if streaming:
        threading.Thread(target=publish, daemon=True, name="ask-preview").start()

    try:
        command = [codex_path, "app-server"] if codex_path else None
        result = run_turn(job["messages"], expected_model=job["model"], timeout=75, command=command,
                          warm=warm, on_delta=stream if streaming else None)
        payload = {"provider": job["provider"], "model": result.model, "text": result.text,
                   "input_units": result.input_units, "output_units": result.output_units,
                   "latency_ms": result.latency_ms, "first_token_ms": getattr(result, "first_delta_ms", None),
                   "stage_ms": {**(job.get("stage_ms") or {}), "companion_wait_post": wait_post_ms,
                                **(getattr(result, "stage_ms", None) or {})},
                   "tools_used": False}
    except TransportError as exc:
        # TransportError messages are fixed strings and carry no prompt or account data.
        print(f"Codex subscription turn failed: {exc}", file=sys.stderr, flush=True)
        payload = {"provider": job["provider"], "model": job["model"],
                   "failure": "codex_timeout" if "timeout" in str(exc) else "codex_failed"}
    finally:
        finished.set()
        changed.set()
    post(base, endpoint, token, payload)
    return True


def main():
    parser = argparse.ArgumentParser(description="Run the paired Ask Deeter subscription companion.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--token", default=os.environ.get("DIETER_DEVICE_TOKEN", ""),
                        help="Device token (defaults to DIETER_DEVICE_TOKEN).")
    parser.add_argument("--model", required=True)
    parser.add_argument("--billing-evidence", required=True)
    parser.add_argument("--codex-path", default="", help="Path to the signed-in official Codex executable.")
    parser.add_argument("--poll-seconds", type=float, default=None,
                        help="Fixed seconds between idle polls (default: 2s active / 5s idle).")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not args.token:
        parser.error("a device token is required")
    warm = WarmCodex()
    backoff = 2
    research = {}
    lab = None
    try:
        from lab_runner import LabRunner
        from pathlib import Path
        lab = LabRunner(state_dir=Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Dieter" / "lab-state")
    except ImportError:
        lab = None  # not Windows or not set up: Lab runs simply never start here
    last_job_at = None
    try:
        while True:
            warm.expire()
            try:
                handled = work_once(args.url, args.token, args.model, args.billing_evidence, args.codex_path,
                                    warm=warm, research=research, lab=lab)
                backoff = 2
            except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
                if args.once:
                    raise
                delay = 60 if isinstance(exc, urllib.error.HTTPError) and exc.code in {401, 403} else backoff
                print(f"Companion wait error ({type(exc).__name__}); retrying in {delay}s",
                      file=sys.stderr, flush=True)
                time.sleep(delay)
                backoff = min(30, backoff * 2)
                continue
            if args.once:
                return
            if handled:
                last_job_at = time.monotonic()
            else:
                time.sleep(_poll_delay(last_job_at, poll_seconds=args.poll_seconds))
    finally:
        warm.close()


if __name__ == "__main__":
    main()
