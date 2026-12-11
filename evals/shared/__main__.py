import argparse
import json
from pathlib import Path

from .runner import score, unavailable


def main():
    parser = argparse.ArgumentParser(description="Score synthetic shared-intelligence responses")
    parser.add_argument("--responses", help="JSON object keyed by case id")
    parser.add_argument("--provider", default="unspecified")
    parser.add_argument("--model", default="unspecified")
    args = parser.parse_args()
    report = (score(json.loads(Path(args.responses).read_text(encoding="utf-8")), provider=args.provider,
                    model=args.model) if args.responses else unavailable())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

