"""Print the Studio regression coverage table, built from tests/studio_reports/ (Studio #194).

    python scripts/studio_regression_coverage.py            # the table, as Markdown
    python scripts/studio_regression_coverage.py --completed  # just the audited report numbers

The table isn't committed: one file per report means parallel builds never edit the same page.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.issues import regression_coverage  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--completed", action="store_true", help="print the audited report numbers only")
    args = parser.parse_args(argv)
    if args.completed:
        print(" ".join(str(n) for n in regression_coverage.completed()))
    else:
        sys.stdout.write(regression_coverage.render_coverage(regression_coverage.entries()))


if __name__ == "__main__":
    main()
