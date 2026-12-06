"""python -m evals.memory anthropic openai : real model calls with invented data (a few dollars). Prints a summary."""

import json
import sys

from core import ai
from evals.memory.runner import run, summarize


def main(names):
    report = {}
    for name in names or ["anthropic"]:
        provider = ai.OpenAIProvider() if name == "openai" else ai.AnthropicProvider()
        report[name] = summarize(run(provider))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
