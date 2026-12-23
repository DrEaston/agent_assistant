"""Run with: python -m apps.studio_demo --seed --database .local/studio-demo.db"""

import argparse
import os
from pathlib import Path

import uvicorn

from .app import create_app
from .auth import PilotAuth


def validate_host_auth(host: str, auth: PilotAuth | None) -> None:
    if host not in {"127.0.0.1", "::1", "localhost"} and not auth:
        raise ValueError("non-loopback hosts require pilot authentication")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the isolated local Studio synthetic demo")
    parser.add_argument("--database", default=".local/studio-demo.db", help="fresh local SQLite path")
    parser.add_argument("--seed", action="store_true", help="replace demo tables with synthetic fixture data")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    owner_password = os.environ.get("STUDIO_PILOT_OWNER_PASSWORD")
    operator_token = os.environ.get("STUDIO_PILOT_OPERATOR_TOKEN")
    auth = PilotAuth.local(owner_password, operator_token) if owner_password and operator_token else None
    try:
        validate_host_auth(args.host, auth)
    except ValueError as exc:
        parser.error(str(exc))
    app = create_app(Path(args.database), workspace_id=1, seed_demo=args.seed, auth=auth)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
