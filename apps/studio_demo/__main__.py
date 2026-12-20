"""Run with: python -m apps.studio_demo --seed --database .local/studio-demo.db"""

import argparse
from pathlib import Path

import uvicorn

from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the isolated local Studio synthetic demo")
    parser.add_argument("--database", default=".local/studio-demo.db", help="fresh local SQLite path")
    parser.add_argument("--seed", action="store_true", help="replace demo tables with synthetic fixture data")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    app = create_app(Path(args.database), workspace_id=1, seed_demo=args.seed)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
