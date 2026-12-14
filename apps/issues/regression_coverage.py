"""Studio regression dispositions, one small file per report (Studio #117, #194).

Each audited report has `tests/studio_reports/NNN.json` (its number, zero-padded to three digits) holding its
disposition: a report-numbered test, `not_testable` with a replacement check, or `not_behavior`. A report with a
file counts as audited and complete, so there is no shared list to edit and two builds in different areas never
touch the same file. The completion gate reads the deployed files; the coverage table is generated on demand.
"""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = ROOT / "tests" / "studio_reports"
KINDS = ("test", "not_testable", "not_behavior")


def path_for(report_id):
    """Where a report's disposition file lives."""
    return REPORTS_DIR / f"{int(report_id):03d}.json"


def read(report_id, folder=None):
    """A report's disposition, or None when it has no readable file."""
    try:
        wanted = int(report_id)
        path = (Path(folder) / f"{wanted:03d}.json") if folder else path_for(wanted)
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return row if isinstance(row, dict) and row.get("report") == wanted else None


def has_disposition(report_id):
    """Whether the deployed files have an explicit disposition for this report."""
    row = read(report_id)
    return bool(row) and row.get("kind") in KINDS


def entries(folder=None):
    """Every report's disposition, in report order."""
    folder = Path(folder) if folder else REPORTS_DIR
    found = [json.loads(path.read_text(encoding="utf-8")) for path in folder.glob("*.json")]
    return sorted(found, key=lambda row: row.get("report", 0))


def completed(folder=None):
    """The audited, completed report numbers: every report with a file."""
    return [row["report"] for row in entries(folder)]


def render_coverage(rows):
    """The readable report-to-protection table."""
    lines = [
        "# Studio regression coverage",
        "",
        "Generated from `tests/studio_reports/` by `python scripts/studio_regression_coverage.py`.",
        "",
        "| Report | Disposition | Protection |",
        "| ---: | --- | --- |",
    ]
    for row in rows:
        if row["kind"] == "test":
            protection = "<br>".join(f"`{name}`" for name in row["tests"])
        elif row["kind"] == "not_testable":
            protection = f'{row["reason"]} Replacement: {row["replacement_check"]}'
        else:
            protection = row["reason"]
        lines.append(f'| #{row["report"]} | `{row["kind"]}` | {protection} |')
    return "\n".join(lines) + "\n"
