"""One command to rebuild the capstone's H1, H2 and 18x400 numbers and charts from stored data.

    DB_PATH=projects.db python scripts/capstone_report.py --user 1 [--out data/capstone_results]

Writes results.json and SVG charts (summary numbers only) and prints a short summary. They're private: data/ is
ignored by git, and scripts/check_public_files.py refuses to commit them from anywhere else.
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database import Database  # noqa: E402
from apps.trainer import capstone_report  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", type=int, required=True, help="Dieter user id")
    parser.add_argument("--db", default=os.getenv("DB_PATH", "projects.db"))
    parser.add_argument("--out", default=str(ROOT / "data" / "capstone_results"))
    args = parser.parse_args(argv)
    db = Database(args.db)
    db.init()
    result = capstone_report.build(db, args.user)
    capstone_report.write(result, Path(args.out))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
