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


def record_event(path):
    """CLI hook. Never copy prompts, paths, tool arguments or transcripts."""
    event = json.load(sys.stdin.buffer)
    if event.get("hookEventName") != "PostInvocation":
        print('{"decision":"deny","reason":"No tools in the model check."}')
        return
    conversation, model = event.get("conversationId"), event.get("modelName")
    valid = (isinstance(conversation, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", conversation)
             and isinstance(model, str) and re.fullmatch(r"[a-z0-9.-]{1,47}", model))
    with path.open("a", encoding="ascii") as f:
        print(json.dumps([conversation, model] if valid else None), file=f)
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
    handler = {"type": "command", "command": command, "timeout": 10}
    hooks = {"model-check": {"PostInvocation": [handler],
                             "PreToolUse": [{"matcher": ".*", "hooks": [handler]}]}}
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
        if not evidence.is_file():
            return False, "No PostInvocation record. Model unverified."
        records = [json.loads(line) for line in evidence.read_text(encoding="ascii").splitlines()]
        if not records or not all(isinstance(row, list) and len(row) == 2
                                  and row[0] and row[0] == result.get("conversation_id")
                                  and worker.model_company(row[1]) for row in records):
            return False, "Invalid or unrelated model evidence."
        actual = records[0][1]
        if any(row[1] != actual for row in records) or any(
                key in result and result[key] != actual for key in ("model_id", "model")):
            return False, "Conflicting model evidence."
        return actual == requested, f"Requested {requested}. Observed {actual}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--one-turn", action="store_true", help="Use one quota-checked subscription turn.")
    mode.add_argument("--record", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.record:
        record_event(args.record)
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
