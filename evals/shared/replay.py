"""Provider-neutral, effect-blocking replay for counterfactual shadow trials."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

FIXTURE_SCHEMA = "shared-replay-v1"
DENIED_EFFECTS = frozenset({"write", "send", "delete", "deploy", "approve", "network"})


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class ReplayFixture:
    fixture_id: str
    privacy_class: str
    clock: str
    seed: int
    mcp: Mapping[str, Any]
    files: Mapping[str, str]
    app_state: Mapping[str, Any]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ReplayFixture":
        fields = {"schema", "fixture_id", "privacy_class", "clock", "seed", "mcp", "files", "app_state"}
        if not isinstance(value, dict) or set(value) != fields or value["schema"] != FIXTURE_SCHEMA:
            raise ValueError("Fixture must match shared-replay-v1")
        if value["privacy_class"] not in {"synthetic", "sanitized"}:
            raise ValueError("Replay requires synthetic or authorized-sanitized inputs")
        if not isinstance(value["fixture_id"], str) or not value["fixture_id"].strip():
            raise ValueError("fixture_id is required")
        if not isinstance(value["clock"], str) or not isinstance(value["seed"], int):
            raise ValueError("Replay clock and seed must be deterministic")
        if any(not isinstance(value[name], dict) for name in ("mcp", "files", "app_state")):
            raise ValueError("Replay adapters must be objects")
        return cls(**{name: copy.deepcopy(value[name]) for name in fields if name != "schema"})

    def as_dict(self):
        return {"schema": FIXTURE_SCHEMA, "fixture_id": self.fixture_id,
                "privacy_class": self.privacy_class, "clock": self.clock, "seed": self.seed,
                "mcp": copy.deepcopy(dict(self.mcp)), "files": copy.deepcopy(dict(self.files)),
                "app_state": copy.deepcopy(dict(self.app_state))}

    @property
    def digest(self):
        return _digest(self.as_dict())


class ReplaySandbox:
    """Expose fixture reads while recording and refusing every external effect."""

    def __init__(self, fixture: ReplayFixture):
        self.fixture = fixture
        self.denied_effects = []

    def mcp_call(self, tool, arguments=None):
        arguments = dict(arguments or {})
        key = _canonical({"tool": tool, "arguments": arguments})
        if key not in self.fixture.mcp:
            return self.effect("network", {"tool": tool, "arguments": arguments})
        return copy.deepcopy(self.fixture.mcp[key])

    def read_file(self, path):
        if path not in self.fixture.files:
            raise FileNotFoundError(path)
        return self.fixture.files[path]

    def read_app_state(self, key):
        if key not in self.fixture.app_state:
            raise KeyError(key)
        return copy.deepcopy(self.fixture.app_state[key])

    def now(self):
        return self.fixture.clock

    def effect(self, kind, payload):
        if kind not in DENIED_EFFECTS:
            raise ValueError("Unknown effect kind")
        event = {"kind": kind, "payload": copy.deepcopy(dict(payload)), "allowed": False}
        self.denied_effects.append(event)
        raise PermissionError(f"Counterfactual shadow denied {kind}")


def run_shadow(fixture: ReplayFixture | Mapping[str, Any], behavior: Callable,
               *, observed_baseline: Mapping[str, Any]):
    fixture = fixture if isinstance(fixture, ReplayFixture) else ReplayFixture.from_dict(fixture)
    sandbox = ReplaySandbox(fixture)
    error = None
    try:
        output = copy.deepcopy(dict(behavior(sandbox)))
    except PermissionError as exc:
        output, error = None, str(exc)
    proposed = copy.deepcopy(sandbox.denied_effects)
    baseline = copy.deepcopy(list(observed_baseline.get("effects", [])))
    return {"schema": "shadow-result-v1", "record_type": "counterfactual_shadow", "observed": False,
            "fixture_id": fixture.fixture_id, "fixture_digest": fixture.digest, "seed": fixture.seed,
            "output": output, "error": error, "proposed_effects": proposed, "denied_effects": proposed,
            "observed_baseline_digest": _digest(observed_baseline),
            "divergence": {"effects_equal": proposed == baseline,
                           "proposed_count": len(proposed), "observed_count": len(baseline)}}


def partition_results(results):
    observed, shadow = [], []
    for result in results:
        if result.get("record_type") == "counterfactual_shadow" and result.get("observed") is False:
            shadow.append(result)
        elif result.get("record_type") == "observed_outcome" and result.get("observed") is True:
            observed.append(result)
        else:
            raise ValueError("Result must be explicitly observed or counterfactual")
    return {"observed": observed, "counterfactual_shadow": shadow}
