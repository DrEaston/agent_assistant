"""python -m evals.memory anthropic openai : real model calls with invented data (a few dollars). Prints a summary."""

import json
import sys

from core import ai
from evals.memory.runner import compare_continuity, run, summarize


def main(names):
    report = {}
    results = {}
    for name in names or ["anthropic"]:
        provider = ai.OpenAIProvider() if name == "openai" else ai.AnthropicProvider()
        results[name] = run(provider)
        report[name] = summarize(results[name])
    if "anthropic" in results and "openai" in results:
        report["continuity"] = {
            "left": "anthropic", "right": "openai",
            "by_setup": compare_continuity(results["anthropic"], results["openai"]),
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
