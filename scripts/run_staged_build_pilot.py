"""Print the offline Studio #173 paired-pilot result as JSON."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.staged_build_pilot import run_paired_pilot
from core.staged_builds import preflight_installed_runners


if __name__ == "__main__":
    result = run_paired_pilot()
    result["capabilities"] = [capability.__dict__ for capability in preflight_installed_runners()]
    print(json.dumps(result, indent=2, sort_keys=True))
