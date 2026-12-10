"""The deployed Studio regression dispositions used by the completion gate."""

import json
from pathlib import Path


MANIFEST = Path(__file__).resolve().parents[2] / "tests" / "studio_regressions.json"


def has_disposition(report_id):
    """Whether the deployed manifest has an explicit disposition for this report."""
    try:
        wanted = int(report_id)
        rows = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    return any(row.get("report") == wanted and row.get("kind") in
               ("test", "not_testable", "not_behavior") for row in rows)

