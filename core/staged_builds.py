"""Provider-neutral contracts for staged builds (Studio #173).

This module deliberately does not dispatch work.  It describes and validates the
artifacts that a later orchestrator may pass between stages, and offers a
read-only preflight for locally installed runners.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


TIERS = frozenset({"economical", "strong"})
ROLES = ("plan", "build", "review", "repair")
MAX_HANDOFF_BYTES = 16_384
MAX_LIST_ITEMS = 50
MAX_TEXT_CHARS = 4_000


class ContractError(ValueError):
    """A staged-build contract is malformed or exceeds its bounds."""


@dataclass(frozen=True)
class StageProfile:
    """Model tiers for one runner; provider model names never enter the profile."""

    name: str
    version: int
    stages: Mapping[str, str]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "StageProfile":
        name = value.get("name")
        version = value.get("version")
        stages = value.get("stages")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ContractError("profile name must be 1-80 characters")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ContractError("profile version must be a positive integer")
        if not isinstance(stages, dict) or set(stages) != set(ROLES):
            raise ContractError(f"profile stages must be exactly: {', '.join(ROLES)}")
        if any(tier not in TIERS for tier in stages.values()):
            raise ContractError("stage tiers must be economical or strong")
        return cls(name.strip(), version, dict(stages))


HANDOFF_FIELDS = {
    "plan": {
        "goal": str,
        "acceptance_checks": list,
        "expected_files": list,
        "constraints": list,
        "decisions": list,
        "unknowns": list,
        "test_commands": list,
    },
    "result": {
        "files_changed": list,
        "tests": list,
        "deviations": list,
        "unresolved_risks": list,
        "commit": str,
    },
    "review": {
        "verdict": str,
        "repairs": list,
    },
}


def validate_handoff(kind: str, value: Mapping[str, Any]) -> dict[str, Any]:
    """Return a safe copy of a bounded handoff or reject the whole artifact."""

    fields = HANDOFF_FIELDS.get(kind)
    if fields is None:
        raise ContractError("unknown handoff kind")
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ContractError(f"{kind} handoff fields do not match the contract")
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractError("handoff must be JSON serializable") from exc
    if len(encoded) > MAX_HANDOFF_BYTES:
        raise ContractError("handoff exceeds the byte limit")
    for field, expected_type in fields.items():
        item = value[field]
        if not isinstance(item, expected_type):
            raise ContractError(f"{field} has the wrong type")
        if isinstance(item, str) and len(item) > MAX_TEXT_CHARS:
            raise ContractError(f"{field} exceeds the text limit")
        if isinstance(item, list):
            if len(item) > MAX_LIST_ITEMS:
                raise ContractError(f"{field} has too many items")
            if any(not isinstance(entry, (str, dict)) for entry in item):
                raise ContractError(f"{field} entries must be text or objects")
            if any(len(json.dumps(entry, ensure_ascii=False)) > MAX_TEXT_CHARS for entry in item):
                raise ContractError(f"{field} contains an oversized entry")
    if kind == "review":
        if value["verdict"] not in {"pass", "repair"}:
            raise ContractError("review verdict must be pass or repair")
        if value["verdict"] == "pass" and value["repairs"]:
            raise ContractError("a passing review cannot request repairs")
        if value["verdict"] == "repair" and not value["repairs"]:
            raise ContractError("a repair review needs an actionable repair")
        for repair in value["repairs"]:
            if not isinstance(repair, dict) or set(repair) != {"severity", "evidence", "instruction"}:
                raise ContractError("each repair needs severity, evidence, and instruction")
            if repair["severity"] not in {"low", "medium", "high"}:
                raise ContractError("repair severity must be low, medium, or high")
            if any(not isinstance(repair[key], str) for key in ("evidence", "instruction")):
                raise ContractError("repair evidence and instruction must be text")
            if not repair["evidence"].strip() or not repair["instruction"].strip():
                raise ContractError("repair evidence and instruction must be actionable")
    return json.loads(encoded)


@dataclass(frozen=True)
class RunnerCapability:
    runner: str
    installed: bool
    version: str | None
    model_flag: bool
    structured_output: bool
    model_availability: str
    usage_counters: str
    error: str | None = None


def preflight_runner(
    runner: str,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> RunnerCapability:
    """Inspect supported local CLI flags without signing in or making a model call."""

    specs = {
        "claude": ("claude", ["--version"], ["--help"], "--model", ("--json-schema", "--output-format")),
        "codex": ("codex", ["--version"], ["exec", "--help"], "--model", ("--json", "--output-last-message")),
    }
    if runner not in specs:
        raise ContractError("runner must be claude or codex")
    command, version_args, help_args, model_flag, structured_flags = specs[runner]
    executable = which(command)
    if not executable:
        return RunnerCapability(runner, False, None, False, False, "unknown", "unknown")
    try:
        version_result = run([executable, *version_args], capture_output=True, text=True, timeout=10, check=False)
        help_result = run([executable, *help_args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return RunnerCapability(runner, True, None, False, False, "unknown", "unknown", type(exc).__name__)
    version = (version_result.stdout or version_result.stderr).strip().splitlines()
    help_text = f"{help_result.stdout}\n{help_result.stderr}"
    return RunnerCapability(
        runner=runner,
        installed=True,
        version=version[0][:200] if version else None,
        model_flag=model_flag in help_text,
        structured_output=all(flag in help_text for flag in structured_flags),
        # Help/version cannot prove account entitlements or per-run counters.
        model_availability="unknown",
        usage_counters="unknown",
        error=None if help_result.returncode == 0 else f"help exited {help_result.returncode}",
    )


def preflight_installed_runners(**kwargs: Any) -> list[RunnerCapability]:
    return [preflight_runner(runner, **kwargs) for runner in ("claude", "codex")]


@dataclass(frozen=True)
class StageContext:
    """The existing reservation that every stage must retain."""

    reservation_id: str
    worktree: Path
    runner: str
    mode: str = "dry-run"

    def __post_init__(self) -> None:
        if not self.reservation_id.strip():
            raise ContractError("reservation_id is required")
        if self.runner not in {"claude", "codex"}:
            raise ContractError("runner must be claude or codex")
        if self.mode not in {"dry-run", "replay"}:
            raise ContractError("staged execution is limited to dry-run or replay")
        object.__setattr__(self, "worktree", self.worktree.resolve())


@dataclass(frozen=True)
class StageEvent:
    role: str
    tier: str
    read_only: bool
    outcome: str
    escalation_reason: str | None = None


@dataclass(frozen=True)
class StageExecution:
    """Executor-enforced stage result tied to the active lease and worktree."""

    handoff: Mapping[str, Any]
    reservation_id: str
    worktree: Path
    read_only: bool
    tests_passed: bool | None = None


@dataclass(frozen=True)
class StagedRunResult:
    outcome: str
    plan: Mapping[str, Any]
    build: Mapping[str, Any]
    review: Mapping[str, Any]
    events: tuple[StageEvent, ...]


StageExecutor = Callable[[str, str, bool, Mapping[str, Any]], StageExecution]


def _execute_stage(
    context: StageContext,
    execute: StageExecutor,
    role: str,
    tier: str,
    read_only: bool,
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Require the executor to prove stage isolation instead of trusting intent."""

    execution = execute(role, tier, read_only, value)
    if not isinstance(execution, StageExecution):
        raise ContractError("stage executor must return enforcement metadata")
    if execution.reservation_id != context.reservation_id:
        raise ContractError("stage executor lost the active reservation")
    if execution.worktree.resolve() != context.worktree:
        raise ContractError("stage executor crossed worktrees")
    if execution.read_only is not read_only:
        raise ContractError("stage executor did not enforce the requested access mode")
    if role in {"build", "repair"} and execution.tests_passed is not True:
        raise ContractError("builder tests did not pass")
    return execution.handoff


def run_staged_build(
    context: StageContext,
    profile: StageProfile,
    request: Mapping[str, Any],
    execute: StageExecutor,
    *,
    enabled: bool | None = None,
) -> StagedRunResult:
    """Run an opt-in staged replay without changing reservation or approval policy.

    ``execute`` is supplied by the already-reserved worker. Planner and reviewer
    calls are explicitly read-only; build and the single repair call may edit the
    one resolved worktree in ``context``. This harness never reserves, merges, or
    deploys anything itself.
    """

    if enabled is None:
        enabled = os.getenv("DIETER_STAGED_BUILDS_ENABLED") == "1"
    if not enabled:
        raise ContractError("staged builds are disabled")

    # Re-validate callers that constructed the dataclass directly.
    profile = StageProfile.from_dict({"name": profile.name, "version": profile.version, "stages": dict(profile.stages)})
    envelope = {
        "request": dict(request),
        "reservation_id": context.reservation_id,
        "worktree": str(context.worktree),
        "runner": context.runner,
        "mode": context.mode,
    }
    events: list[StageEvent] = []

    plan = validate_handoff(
        "plan", _execute_stage(context, execute, "plan", profile.stages["plan"], True, envelope),
    )
    events.append(StageEvent("plan", profile.stages["plan"], True, "complete"))
    build_input = {**envelope, "plan": plan}
    build = validate_handoff(
        "result", _execute_stage(context, execute, "build", profile.stages["build"], False, build_input),
    )
    events.append(StageEvent("build", profile.stages["build"], False, "complete"))
    review_input = {**build_input, "build": build}
    review = validate_handoff(
        "review", _execute_stage(context, execute, "review", profile.stages["review"], True, review_input),
    )
    events.append(StageEvent("review", profile.stages["review"], True, review["verdict"]))

    if review["verdict"] == "pass":
        return StagedRunResult("pass", plan, build, review, tuple(events))

    high_severity = any(item["severity"] == "high" for item in review["repairs"])
    cannot_proceed = any(item["instruction"] == "cannot_proceed" for item in review["repairs"])
    repair_tier = "strong" if high_severity or cannot_proceed else profile.stages["repair"]
    reason = "high_severity" if high_severity else "cannot_proceed" if cannot_proceed else None
    repair_input = {**review_input, "review": review}
    build = validate_handoff(
        "result", _execute_stage(context, execute, "repair", repair_tier, False, repair_input),
    )
    events.append(StageEvent("repair", repair_tier, False, "complete", reason))
    final_input = {**build_input, "build": build, "prior_review": review}
    review = validate_handoff(
        "review", _execute_stage(context, execute, "review", profile.stages["review"], True, final_input),
    )
    events.append(StageEvent("review", profile.stages["review"], True, review["verdict"]))
    return StagedRunResult(review["verdict"], plan, build, review, tuple(events))
