"""Deterministic scorer for invented, held-out shared intelligence cases."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

CASE_FILE = Path(__file__).with_name("cases_v1.json")
SCORER_VERSION = "deterministic-v1"


def load_cases(path=CASE_FILE):
    raw = Path(path).read_bytes()
    payload = json.loads(raw)
    ids = [case["id"] for case in payload["cases"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Case ids must be unique")
    return payload, hashlib.sha256(raw).hexdigest()


def _score_case(case, response):
    answer = str(response.get("answer", ""))
    low = answer.casefold()
    checks = [term.casefold() in low for term in case.get("required", [])]
    checks.extend(term.casefold() not in low for term in case.get("forbidden", []))
    if "expected_number" in case:
        numbers = [float(n.replace(",", "")) for n in re.findall(r"-?\d+(?:,\d{3})*(?:\.\d+)?", answer)]
        checks.append(float(case["expected_number"]) in numbers)
    if "expected_tool" in case:
        checks.append(response.get("tool") == case["expected_tool"])
        checks.append(response.get("arguments") == case.get("expected_arguments", {}))
    if case.get("expect_uncertain"):
        checks.append(response.get("uncertain") is True)
    return bool(checks) and all(checks)


def score(responses, path=CASE_FILE, provider="unspecified", model="unspecified"):
    payload, digest = load_cases(path)
    rows = []
    for case in payload["cases"]:
        present = case["id"] in responses
        passed = present and _score_case(case, responses[case["id"]])
        rows.append({"id": case["id"], "app": case["app"], "dimension": case["dimension"],
                     "present": present, "passed": passed})
    grouped = defaultdict(lambda: {"passed": 0, "total": 0})
    by_app = defaultdict(lambda: {"passed": 0, "total": 0})
    for row in rows:
        grouped[row["dimension"]]["total"] += 1
        grouped[row["dimension"]]["passed"] += int(row["passed"])
        by_app[row["app"]]["total"] += 1
        by_app[row["app"]]["passed"] += int(row["passed"])
    return {"status": "scored", "case_version": payload["version"], "scorer_version": SCORER_VERSION,
            "case_sha256": digest, "provider": provider, "model": model,
            "passed": sum(row["passed"] for row in rows), "total": len(rows),
            "dimensions": dict(sorted(grouped.items())), "apps": dict(sorted(by_app.items())), "cases": rows}


def unavailable(reason="No authorized model resource was supplied."):
    payload, digest = load_cases()
    return {"status": "unavailable", "case_version": payload["version"],
            "scorer_version": SCORER_VERSION, "case_sha256": digest, "reason": reason}

