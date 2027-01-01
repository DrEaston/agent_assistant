"""Run the isolated control-plane drill suite and print its JSON result."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.security.control_drills import render_control_drills, run_private_writes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--private-input", help="JSON array of {initial, value, revoked} write cases")
    parser.add_argument("--sandbox", help="new disposable directory for payloads and events (remove after inspection)")
    args = parser.parse_args()
    if args.private_input is None and args.sandbox is None:
        print(render_control_drills())
    elif not args.private_input or not args.sandbox:
        parser.error("--private-input and --sandbox are required together")
    else:
        try:
            events = run_private_writes(args.private_input, args.sandbox)
        except (OSError, ValueError):
            parser.error("cannot run private cases; check input and use a fresh sandbox")
        print(json.dumps({"events": events}, sort_keys=True))
