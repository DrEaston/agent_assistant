"""One opt-in, subscription-only Antigravity model check in a disposable workspace.

Run as the signed-in worker account with --one-turn. Never checks in to Studio,
installs a worker, changes global hooks or uses a repository as the workspace.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile


def _unique_fields(pairs):
    # The isolated (-I) hook cannot import the worker's CLI parser.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated hook field")
    return fields


def record_event(path, kind):
    """CLI hook. Never copy prompts, paths, tool arguments or transcripts."""
    if kind == "PreToolUse":
        print('{"decision":"deny","reason":"No tools in the model check."}')
        return
    # One user turn may entail several model calls. Only the first may start,
    # even if the CLI repeats invocation zero. A failed hook must return a
    # termination decision with exit code zero, or the CLI ignores the error.
    try:
        event = json.load(sys.stdin.buffer, object_pairs_hook=_unique_fields)
        if (not isinstance(event, dict) or event.get("hookEventName") != kind
                or type(event.get("invocationNum")) is not int or event["invocationNum"] != 0):
            raise ValueError
        conversation, model = event.get("conversationId"), event.get("modelName")
        if not (isinstance(conversation, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", conversation)
                and isinstance(model, str) and re.fullmatch(r"[a-z0-9.-]{1,47}", model)):
            raise ValueError
        with path.open("x" if kind == "PreInvocation" else "a", encoding="ascii") as f:
            print(json.dumps([kind, conversation, model]), file=f)
    except (OSError, ValueError, RecursionError):
        # Do not let a prior valid pair pass if the CLI ignores termination.
        try:
            with path.open("a", encoding="ascii") as f:
                print("null", file=f)
        except OSError:
            pass
        print('{"terminationBehavior":"terminate","injectSteps":['
              '{"errorMessage":{"userMessage":"Invalid or repeated model check."}}]}')
        return
    print("{}")


def install_scratch_hook(workspace, evidence):
    # Google runs the command via cmd.exe on Windows, sh elsewhere. Only trusted
    # absolute paths go into the command, never values from the hook payload.
    args = [sys.executable, "-I", str(Path(__file__).resolve()), "--record", str(evidence)]
    if os.name == "nt":
        if any(re.search(r'[%!"\r\n]', s) for s in args):
            raise ValueError("unsupported command path")
        command = " ".join(f'"{s}"' for s in args)
    else:
        command = shlex.join(args)

    def handler(kind):
        return {"type": "command", "command": f"{command} --event {kind}", "timeout": 10}

    hooks = {"model-check": {"PreInvocation": [handler("PreInvocation")],
                             "PostInvocation": [handler("PostInvocation")],
                             "PreToolUse": [{"matcher": ".*", "hooks": [handler("PreToolUse")]}]}}
    folder = workspace / ".agents"
    folder.mkdir()
    (folder / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")


def check_model(worker, runner):
    requested, reason = worker.preflight(runner)
    if not requested:
        return False, f"No turn started ({reason})."
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp).resolve() / "scratch"
        workspace.mkdir()
        evidence = workspace.parent / "invocations"
        install_scratch_hook(workspace, evidence)
        cmd = worker.agy_command("Reply only with OK. Do not use tools.", requested, 1)
        settings = cmd.index("--settings") + 1
        cmd[settings] = json.dumps({**worker.SESSION_SETTINGS, "toolPermission": "strict",
                                    "artifactReviewPolicy": "request-review"})
        out = runner(cmd, workspace, env=worker.system_env(), timeout=75, stdin=subprocess.DEVNULL)
        result = worker.parse_agy_json(out.stdout)
        if out.returncode or result.get("status") != "SUCCESS" or result.get("error"):
            return False, "CLI turn failed. No retry."
        if "num_turns" in result and (type(result["num_turns"]) is not int or result["num_turns"] != 1):
            return False, "Conflicting CLI turn count. Model unverified."
        if not evidence.is_file():
            return False, "No invocation records. Model unverified."
        records = [json.loads(line) for line in evidence.read_text(encoding="ascii").splitlines()]
        if (len(records) != 2 or not all(isinstance(row, list) and len(row) == 3
                                         and row[1] and row[1] == result.get("conversation_id")
                                         and worker.model_company(row[2]) for row in records)
                or [row[0] for row in records] != ["PreInvocation", "PostInvocation"]):
            return False, "Invalid or unrelated model evidence."
        actual = records[1][2]
        if records[0][2] != actual or any(
                key in result and result[key] != actual for key in ("model_id", "model")):
            return False, "Conflicting model evidence."
        return actual == requested, f"Requested {requested}. Observed {actual}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--one-turn", action="store_true", help="Use one quota-checked subscription turn.")
    mode.add_argument("--record", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--event", choices=("PreInvocation", "PostInvocation", "PreToolUse"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if bool(args.record) != bool(args.event):
        parser.error("Incomplete hook command")
    if args.record:
        record_event(args.record, args.event)
        return 0
    import antigravity_build_worker as worker

    guard = worker.single_instance_socket()
    if guard is None:
        print("Worker busy. No turn started.")
        return 1
    with guard:
        try:
            ok, message = check_model(worker, worker.run)
        except (OSError, ValueError, subprocess.SubprocessError):
            ok, message = False, "Check failed. Model unverified."
        print(message)
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
