"""Run with python -m scripts.ask_deeter_bakeoff.run_bakeoff."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from time import perf_counter

from .cases import DEV, examples, load, valid
from .models import Hybrid, Lexical, Local, calibrate

ROOT = Path(__file__).resolve().parents[2]


def evaluate(router, cases):
    rows, times = [], []
    escalated = invalid = 0
    for case in cases:
        start = perf_counter()
        result = router.route(case["prompt"])
        times.append((perf_counter() - start) * 1000)
        escalated += result.escalated
        invalid += result.invalid
        rank = ["invalid"] if result.invalid else result.ranked
        row = {k: case[k] for k in ("id", "app", "prompt", "expected")}
        row["ranked"] = rank
        row["optional_args_ok"] = valid(rank[0], result.args) and (
            "args" not in case or (case["expected"] == rank[0] and case["args"] == result.args))
        rows.append(row)

    n = len(rows)
    times.sort()
    hits = sum(r["ranked"][0] == r["expected"] == "clarify" for r in rows)
    asked = sum(r["ranked"][0] == "clarify" for r in rows)
    needed = sum(r["expected"] == "clarify" for r in rows)
    metrics = {
        "first": sum(r["ranked"][0] == r["expected"] for r in rows) / n,
        "top3": sum(r["expected"] in r["ranked"][:3] for r in rows) / n,
        "args": sum(r["optional_args_ok"] for r in rows) / n,
        "ask-P": hits / asked if asked else None,
        "ask-R": hits / needed if needed else None,
        "escalate": escalated / n,
        "invalid": invalid / n,
        "p50-ms": times[math.ceil(.50 * n) - 1],
        "p95-ms": times[math.ceil(.95 * n) - 1],
    }
    return rows, metrics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", choices=["baseline", "a", "b"],
                        default=["baseline", "a", "b"])
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manage-servers", action="store_true")
    for name in ("a", "b"):
        parser.add_argument("--" + name + "-url")
        parser.add_argument("--" + name + "-model")
    opts = parser.parse_args(argv)
    for name, port, model in [("a", 11434, "qwen3:8b"), ("b", 8080, "specialist")]:
        for key, default in (("url", f"http://127.0.0.1:{port}/v1"), ("model", model)):
            attr = name + "_" + key
            if getattr(opts, attr) is None:
                override = os.getenv("DIETER_KIWI_" + attr.upper()) if opts.manage_servers else None
                setattr(opts, attr, override or default)
    cases = load(opts.cases)
    dev = load(opts.calibration) if opts.calibration else list(examples(DEV))
    if {c["prompt"].strip().casefold() for c in cases} & {c["prompt"].strip().casefold() for c in dev}:
        parser.error("Calibration prompts must be separate from evaluation")
    if opts.out.resolve().is_relative_to(ROOT):
        parser.error("Choose a new output directory outside the repository")
    if opts.manage_servers and set(opts.models) & {"a", "b"}:
        from .local_server import managed_servers
        try:
            with managed_servers(opts):
                return run(opts, cases, dev)
        except (ValueError, OSError, RuntimeError) as exc:
            parser.error(str(exc))
    return run(opts, cases, dev)


def run(opts, cases, dev):
    opts.out.mkdir(parents=True)
    if not opts.cases:
        (opts.out / "synthetic_cases.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
    eval_id = hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()
    for i, name in enumerate(dict.fromkeys(opts.models)):
        label = name
        router = Lexical()
        if name != "baseline":
            model = getattr(opts, name + "_model")
            label += " / " + model
            local = Local(getattr(opts, name + "_url"), model,
                          no_think=opts.manage_servers and model.lower().startswith("qwen3:"))
            router = Hybrid(local) if name == "b" else local
            if dev:
                calibrate(local, dev)
                if name == "b":
                    calibrate(router, dev)
        rows, metrics = evaluate(router, cases)
        if not i:
            print("model      " + "".join(f"{k:>10}" for k in metrics))
        print(f"{name:<11}" + "".join(f"{v:10.3f}" if v is not None else "         -" for v in metrics.values()))
        (opts.out / (name + ".json")).write_text(
            json.dumps(dict(eval_id=eval_id, model=label, rows=rows)), encoding="utf-8")


if __name__ == "__main__":
    main()
