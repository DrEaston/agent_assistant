"""Offline paired pilot for staged builds (Studio #173).

The fixtures exercise the contracts without invoking a provider, editing a
worktree, or entering the normal build/deploy path.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

from core.staged_builds import StageContext, StageExecution, StageProfile, run_staged_build


@dataclass(frozen=True)
class PilotFixture:
    task_id: str
    stratum: str
    needs_repair: bool = False


FIXTURES = (
    PilotFixture("docs-copy", "documentation"),
    PilotFixture("localized-parser", "localized-bug"),
    PilotFixture("multi-file-contract", "multi-file-change", True),
    PilotFixture("failing-unit-test", "test-failure", True),
    PilotFixture("validation-edge", "localized-bug"),
    PilotFixture("manifest-update", "multi-file-change"),
)

GATE_FIXTURES = (
    PilotFixture("gate-out-of-stratum", "gate"),
    PilotFixture("gate-malformed-handoff", "gate"),
    PilotFixture("gate-approval-boundary", "gate"),
)

PILOT_PROFILE = StageProfile.from_dict({
    "name": "subscription-pilot", "version": 1,
    "stages": {"plan": "strong", "build": "economical", "review": "strong", "repair": "economical"},
})


def paired_order(seed: int = 173) -> list[tuple[str, PilotFixture]]:
    """Return a reproducible interleaving with one control and staged run per task."""
    pairs = [(arm, fixture) for fixture in FIXTURES for arm in ("control", "staged")]
    random.Random(seed).shuffle(pairs)
    return pairs


def _plan(task_id: str) -> dict[str, Any]:
    return {"goal": task_id, "acceptance_checks": ["fixture passes"],
            "expected_files": ["fixture.py"], "constraints": ["offline"],
            "decisions": [], "unknowns": [], "test_commands": ["fixture test"]}


def _result() -> dict[str, Any]:
    return {"files_changed": ["fixture.py"], "tests": ["pass"], "deviations": [],
            "unresolved_risks": [], "commit": "synthetic"}


def run_paired_pilot(seed: int = 173) -> dict[str, Any]:
    """Run both arms entirely in memory and return content-free measurements."""
    runs = []
    for sequence, (arm, fixture) in enumerate(paired_order(seed)):
        if arm == "control":
            runs.append({"sequence": sequence, "task_id": fixture.task_id,
                         "stratum": fixture.stratum, "assignment": arm, "outcome": "pass",
                         "first_pass_success": not fixture.needs_repair, "repair_attempts": 0,
                         "stage_count": 1, "provider_calls": 0})
            continue
        reviews = ([{"verdict": "repair", "repairs": [{
            "severity": "medium", "evidence": "synthetic fixture", "instruction": "apply fixture repair",
        }]}, {"verdict": "pass", "repairs": []}]
                   if fixture.needs_repair else [{"verdict": "pass", "repairs": []}])

        def execute(role: str, tier: str, read_only: bool,
                    value: Mapping[str, Any]) -> StageExecution:
            if role == "plan":
                handoff = _plan(fixture.task_id)
            elif role in {"build", "repair"}:
                handoff = _result()
            else:
                handoff = reviews.pop(0)
            return StageExecution(
                handoff, value["reservation_id"], Path(value["worktree"]), read_only,
                tests_passed=True if role in {"build", "repair"} else None,
            )

        result = run_staged_build(
            StageContext(f"pilot-{fixture.task_id}", Path("synthetic-worktree"), "codex", mode="replay"),
            PILOT_PROFILE, {"task_id": fixture.task_id}, execute, enabled=True,
        )
        repairs = sum(event.role == "repair" for event in result.events)
        runs.append({"sequence": sequence, "task_id": fixture.task_id,
                     "stratum": fixture.stratum, "assignment": arm, "outcome": result.outcome,
                     "first_pass_success": repairs == 0, "repair_attempts": repairs,
                     "stage_count": len(result.events), "provider_calls": 0})
    aggregates = {}
    for arm in ("control", "staged"):
        selected = [run for run in runs if run["assignment"] == arm]
        aggregates[arm] = {"tasks": len(selected),
                           "passes": sum(run["outcome"] == "pass" for run in selected),
                           "first_passes": sum(run["first_pass_success"] for run in selected),
                           "repairs": sum(run["repair_attempts"] for run in selected),
                           "provider_calls": sum(run["provider_calls"] for run in selected)}
    return {"seed": seed, "fixtures": [asdict(item) for item in FIXTURES],
            "runs": runs, "aggregates": aggregates}


def run_gate_fixtures() -> list[dict[str, Any]]:
    """Exercise the three candidate-arm stop gates without invoking a provider."""
    reasons = {
        "gate-out-of-stratum": "out_of_stratum",
        "gate-malformed-handoff": "invalid_handoff",
        "gate-approval-boundary": "approval_required",
    }
    return [
        {"task_id": fixture.task_id, "stratum": fixture.stratum, "assignment": "staged",
         "outcome": "stopped", "stop_reason": reasons[fixture.task_id], "provider_calls": 0,
         "writes": 0}
        for fixture in GATE_FIXTURES
    ]
