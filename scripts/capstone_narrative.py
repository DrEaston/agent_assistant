"""One command to rebuild the capstone's portfolio narrative and its charts from stored watch data (Studio #190).

    DB_PATH=projects.db python scripts/capstone_narrative.py --user 1 [--through 2026-12-12] [--out data/capstone_narrative]

Fills docs/capstone_narrative.md and writes narrative.md, results.json and SVG charts. They're private: data/ is
ignored by git, and scripts/check_public_files.py refuses to commit them from anywhere else.
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)                      # the synthetic checks load tests.test_capstone_synthetic from here

from database import Database  # noqa: E402
from apps.trainer import capstone_narrative  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", type=int, required=True, help="Dieter user id")
    parser.add_argument("--db", default=os.getenv("DB_PATH", "projects.db"))
    parser.add_argument("--through", default=None, help="last day to include, like 2026-12-12 (default today)")
    parser.add_argument("--out", default=str(ROOT / "data" / "capstone_narrative"))
    args = parser.parse_args(argv)
    db = Database(args.db)
    db.init()
    result = capstone_narrative.build(db, args.user, through=args.through)
    folder = capstone_narrative.write(result, Path(args.out))
    print(f"Wrote {folder} (private; not for the repository).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
