"""Privacy-safe correction candidates and deterministic mock-tool replay.

The ledger is deliberately provider-neutral.  Callers supply a private SQLite
path; only reviewed, synthetic/sanitized cases may be exported to a suite.
"""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path


SCHEMA_VERSION = "correction-candidate-v1"


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class CorrectionLedger:
    """A private candidate ledger with explicit review and revocation."""

    def __init__(self, path):
        self.path = Path(path)

    def _conn(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE IF NOT EXISTS correction_eval_candidates (
                candidate_id TEXT PRIMARY KEY,
                evidence_digest TEXT NOT NULL UNIQUE,
                source_kind TEXT NOT NULL,
                source_id TEXT NOT NULL,
                privacy_class TEXT NOT NULL,
                task_json TEXT NOT NULL,
                oracle_json TEXT NOT NULL,
                fixture_json TEXT NOT NULL,
                disposition TEXT NOT NULL DEFAULT 'proposed',
                reviewer TEXT,
                review_note TEXT
            )"""
        )
        conn.commit()
        return conn

    def capture(self, *, source_kind, source_id, privacy_class, task, oracle, fixture,
                observed=True):
        if not observed:
            raise ValueError("Correction evidence must be observed, not counterfactual")
        if privacy_class not in {"synthetic", "sanitized"}:
            raise ValueError("Only synthetic or authorized sanitized evidence may be captured")
        evidence = {
            "schema": SCHEMA_VERSION,
            "source_kind": source_kind,
            "source_id": source_id,
            "privacy_class": privacy_class,
            "task": task,
            "oracle": oracle,
            "fixture": fixture,
        }
        evidence_digest = _digest(evidence)
        candidate_id = "correction-" + evidence_digest[:16]
        with closing(self._conn()) as conn:
            conn.execute(
                """INSERT OR IGNORE INTO correction_eval_candidates
                   (candidate_id, evidence_digest, source_kind, source_id, privacy_class,
                    task_json, oracle_json, fixture_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (candidate_id, evidence_digest, source_kind, source_id, privacy_class,
                 _canonical(task), _canonical(oracle), _canonical(fixture)),
            )
            conn.commit()
        return self.get(candidate_id)

    def get(self, candidate_id):
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT * FROM correction_eval_candidates WHERE candidate_id = ?", (candidate_id,)
            ).fetchone()
        if row is None:
            raise KeyError(candidate_id)
        result = dict(row)
        for name in ("task", "oracle", "fixture"):
            result[name] = json.loads(result.pop(name + "_json"))
        return result

    def review(self, candidate_id, *, reviewer, accept, note=""):
        disposition = "accepted" if accept else "rejected"
        with closing(self._conn()) as conn:
            changed = conn.execute(
                """UPDATE correction_eval_candidates
                   SET disposition = ?, reviewer = ?, review_note = ?
                   WHERE candidate_id = ? AND disposition = 'proposed'""",
                (disposition, reviewer, note, candidate_id),
            ).rowcount
            conn.commit()
        if not changed:
            raise ValueError("Only a proposed candidate can be reviewed")
        return self.get(candidate_id)

    def revoke(self, candidate_id, *, reviewer, note):
        with closing(self._conn()) as conn:
            changed = conn.execute(
                """UPDATE correction_eval_candidates
                   SET disposition = 'retired', reviewer = ?, review_note = ?
                   WHERE candidate_id = ? AND disposition = 'accepted'""",
                (reviewer, note, candidate_id),
            ).rowcount
            conn.commit()
        if not changed:
            raise ValueError("Only an accepted candidate can be revoked")
        return self.get(candidate_id)

    def regression_case(self, candidate_id):
        candidate = self.get(candidate_id)
        if candidate["disposition"] != "accepted":
            raise ValueError("Candidate must be accepted before suite promotion")
        return {
            "id": candidate["candidate_id"],
            "app": candidate["task"]["app"],
            "dimension": "corrections",
            "prompt": candidate["task"]["prompt"],
            "fixture": candidate["fixture"],
            "fixture_digest": _digest(candidate["fixture"]),
            **candidate["oracle"],
            "provenance": {
                "source_kind": candidate["source_kind"],
                "source_id": candidate["source_id"],
                "evidence_digest": candidate["evidence_digest"],
                "privacy_class": candidate["privacy_class"],
                "reviewer": candidate["reviewer"],
            },
        }


class MockToolReplay:
    """Deterministic replay that exposes only fixture-defined read tools."""

    def __init__(self, fixture):
        self.fixture = fixture
        self.calls = []
        self.denied_effects = []

    def call(self, tool, arguments=None):
        arguments = arguments or {}
        self.calls.append({"tool": tool, "arguments": arguments})
        responses = self.fixture.get("tool_responses", {})
        if tool not in responses:
            self.denied_effects.append({"tool": tool, "arguments": arguments})
            raise PermissionError("Replay denied an unmocked effect")
        return responses[tool]

    def run(self, behavior):
        return behavior(self)

