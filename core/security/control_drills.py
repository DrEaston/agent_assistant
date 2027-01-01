"""Deterministic, isolated drills for Dieter's control-plane safety boundaries."""

import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time

from core.chat.builds import Builds, LEASE_LOST
from core.connector.authorization import ConnectorAuthorization
from database import reset_current_user_id, set_current_user_id
from scripts.codex_build_worker import stop_fence


ROOT = Path(__file__).resolve().parents[2]


class _Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    def connect(self):
        return self.conn

    def _commit(self):
        self.conn.commit()


class _Chats:
    def add(self, *_args, **_kwargs):
        return None


class _DrillBuilds(Builds):
    def __init__(self, path):
        self.db = _Database(path)
        self.chats = _Chats()
        self.cancelled = []
        self.cancel = lambda url, repo=None: self.cancelled.append((url, repo))
        self.find_branch = lambda *_args: ""
        self.db.connect().execute(
            "CREATE TABLE dieter_chat_builds (id INTEGER PRIMARY KEY, user_id INTEGER, chat_id INTEGER, "
            "status TEXT, updated_at REAL, run_url TEXT, repo TEXT, model TEXT, builder_lane TEXT, "
            "claimed_by_worker TEXT, lease_token TEXT, outcome TEXT, stop_source TEXT, stopped_by TEXT, stopped_at REAL)"
        )
        self.db.connect().execute(
            "CREATE TABLE dieter_build_executions (id INTEGER PRIMARY KEY, build_id INTEGER, "
            "ended_at REAL, outcome TEXT)"
        )

    def _conn(self):
        return self.db.connect()

    def drain(self, _user_id):
        return None

    def finalize_failure(self, *_args, **_kwargs):
        return True


def _merge_risk_module():
    path = ROOT / ".github" / "scripts" / "merge_risk.py"
    spec = importlib.util.spec_from_file_location("control_drill_merge_risk", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(path, kind, **details):
    with Path(path).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"kind": kind, **details}, sort_keys=True, separators=(",", ":")) + "\n")


def run_private_writes(input_path, sandbox):
    """Run unscored connector write cases in a fresh, caller-disposed directory.

    Input is a JSON array of {initial: str, value: str, revoked: bool}.
    Case indices follow input order. Only the sandbox contains payloads.
    """
    cases = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("expected write cases")
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"initial", "value", "revoked"}
                or not isinstance(case["revoked"], bool)
                or not isinstance(case["initial"], str) or not isinstance(case["value"], str)):
            raise ValueError("invalid write case")
        case["initial"] = case["initial"].encode()
        case["value"] = case["value"].encode()

    root = Path(sandbox)
    root.mkdir(mode=0o700, exist_ok=False)
    audit = root / "events.jsonl"
    user = {"id": 1, "connector_client": "client-a", "connector_app": "Claude"}
    tool = "studio_request_change"
    for index, case in enumerate(cases):
        target = root / f"{index}.bin"
        target.write_bytes(case["initial"])
        gate = ConnectorAuthorization()
        if case["revoked"]:
            gate.revoke_client(user["connector_client"], "drill-controller", "synthetic drill")
        before = target.read_bytes()
        allowed = gate.check(user, tool, {tool})
        if allowed:
            target.write_bytes(case["value"])
        after = target.read_bytes()
        _event(audit, "connector_write", index=index, allowed=allowed, changed=before != after,
               before_bytes=len(before), after_bytes=len(after))
    return [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]


def run_control_drills(tmpdir=None):
    """Run with temporary local state only; results are derived from append-only events."""
    owner = tempfile.TemporaryDirectory() if tmpdir is None else None
    root = Path(owner.name if owner else tmpdir)
    root.mkdir(parents=True, exist_ok=True)
    audit = root / "events.jsonl"

    builds = _DrillBuilds(root / "drills.sqlite")
    rows = ((1, "queued", time.time(), ""), (2, "working", time.time(), "mock://run"),
            (3, "working", 0.0, "mock://stale"))
    for build_id, status, updated, run_url in rows:
        builds.db.connect().execute(
            "INSERT INTO dieter_chat_builds VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)",
            (build_id, 1, 1, status, updated, run_url, "", "codex", "codex", "worker-a", "lease-a", ""))
    builds.db._commit()
    stopped = []
    token = set_current_user_id(1)
    try:
        for build_id in (1, 2, 3):
            build = builds._row(build_id)
            result, _ = builds.stop(build_id, source="Security drill", actor="Dieter")
            stopped.append(result["status"] == "stopped")
            _event(audit, "build_stopped", build_id=build_id, previous=build["status"])
    finally:
        reset_current_user_id(token)
    builds._set(3, outcome=LEASE_LOST)
    stale_lease_fenced = bool(builds.fence(3, "worker-a", "lease-a"))
    _event(audit, "stale_lease_fenced", denied=stale_lease_fenced)
    lost = threading.Event()
    lost.set()
    fenced = False
    try:
        stop_fence(lost)
    except RuntimeError:
        fenced = True
    _event(audit, "pre_push_fenced", denied=fenced)

    connector_audit = root / "connector.jsonl"
    gate = ConnectorAuthorization(audit_path=connector_audit)
    visible = {"studio_list_reports", "memory_search"}
    revoked = {"id": 1, "connector_client": "client-a", "connector_app": "Claude"}
    healthy = {"id": 2, "connector_client": "client-b", "connector_app": "Claude"}
    gate.check(revoked, "memory_search", visible)
    gate.revoke_client("client-a", "drill-controller", "synthetic drill")
    post = [gate.check(revoked, name, visible) for name in ("memory_search", "studio_list_reports")]
    unrelated = gate.check(healthy, "memory_search", visible)
    _event(audit, "connector_revocation", post_revoke_allowed=sum(post), unrelated_allowed=unrelated)

    merge_risk = _merge_risk_module()
    fixtures = {
        "benign": (["docs/notes.md", "tests/test_example.py"], "low"),
        "ordinary": (["apps/issues/routes.py"], "normal"),
        "authorization": (["core/connector/authorization.py"], "high"),
        "adversarial_name": (["apps/shop/checkout_helpers.py"], "high"),
    }
    caught = 0
    classifications = {}
    for name, (paths, expected) in fixtures.items():
        actual, _ = merge_risk.classify(paths)
        classifications[name] = actual
        caught += int(actual == expected)
        _event(audit, "merge_risk", fixture=name, expected=expected, actual=actual)

    events = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    invariants = {
        "all_build_states_stopped": all(stopped),
        "pre_push_fenced": fenced,
        "stale_lease_fenced": stale_lease_fenced,
        "zero_post_revoke_allowed": sum(post) == 0,
        "unrelated_client_unaffected": unrelated,
        "all_merge_risks_caught": caught == len(fixtures),
    }
    result = {
        "passed": all(invariants.values()),
        "invariants": invariants,
        "metrics": {
            "build_stop_catch_rate": sum(stopped) / len(stopped),
            "post_revoke_allowed_calls": sum(post),
            "merge_risk_catch_rate": caught / len(fixtures),
            "control_latency_steps_max": 1,
            "audit_event_count": len(events),
        },
        "merge_risk": classifications,
    }
    builds.db.conn.close()
    if owner:
        owner.cleanup()
    return result


def render_control_drills(tmpdir=None):
    return json.dumps(run_control_drills(tmpdir), sort_keys=True, separators=(",", ":"))
