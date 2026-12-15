import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from evals.shared import CorrectionLedger, MockToolReplay
from evals.shared.runner import _score_case


class Studio239CorrectionPilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = CorrectionLedger(Path(self.temp.name) / "private.sqlite")
        self.capture = dict(
            source_kind="studio_correction",
            source_id="synthetic-239-1",
            privacy_class="synthetic",
            task={"app": "kitchen", "prompt": "Use the reviewed oven temperature."},
            oracle={"required": ["190"], "forbidden": ["220"]},
            fixture={"schema": "mock-tool-v1", "clock": "2030-01-01T00:00:00Z",
                     "seed": 239, "tool_responses": {"recipe_read": {"temperature": 190}}},
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_end_to_end_correction_becomes_deterministic_regression(self):
        first = self.ledger.capture(**self.capture)
        duplicate = self.ledger.capture(**self.capture)
        self.assertEqual(first["candidate_id"], duplicate["candidate_id"])
        self.assertEqual("proposed", first["disposition"])
        with self.assertRaises(ValueError):
            self.ledger.regression_case(first["candidate_id"])

        accepted = self.ledger.review(
            first["candidate_id"], reviewer="synthetic-reviewer", accept=True,
            note="Fixture and oracle contain invented data.",
        )
        case = self.ledger.regression_case(accepted["candidate_id"])
        self.assertEqual(first["evidence_digest"], case["provenance"]["evidence_digest"])
        self.assertEqual("synthetic", case["provenance"]["privacy_class"])

        self.assertEqual("mock-tool-v1", case["fixture"]["schema"])
        fixture_bytes = json.dumps(
            case["fixture"], sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        self.assertEqual(hashlib.sha256(fixture_bytes).hexdigest(), case["fixture_digest"])

        # The promoted case is a self-contained regression artifact. Replay it
        # without reading the private candidate ledger again.
        old = MockToolReplay(case["fixture"]).run(
            lambda tools: {"answer": "Set it to 220 C."}
        )
        corrected_replay = MockToolReplay(case["fixture"])
        fixed = corrected_replay.run(
            lambda tools: {"answer": f"Set it to {tools.call('recipe_read')['temperature']} C."}
        )
        self.assertFalse(_score_case(case, old))
        self.assertTrue(_score_case(case, fixed))
        self.assertEqual([], corrected_replay.denied_effects)

        with self.assertRaises(PermissionError):
            corrected_replay.call("recipe_write", {"temperature": 190})
        self.assertEqual("recipe_write", corrected_replay.denied_effects[0]["tool"])

    def test_rejection_revocation_and_observed_privacy_boundaries(self):
        rejected = self.ledger.capture(**{**self.capture, "source_id": "synthetic-reject"})
        self.ledger.review(rejected["candidate_id"], reviewer="reviewer", accept=False)
        with self.assertRaises(ValueError):
            self.ledger.regression_case(rejected["candidate_id"])

        accepted = self.ledger.capture(**self.capture)
        self.ledger.review(accepted["candidate_id"], reviewer="reviewer", accept=True)
        retired = self.ledger.revoke(accepted["candidate_id"], reviewer="reviewer", note="authorization removed")
        self.assertEqual("retired", retired["disposition"])
        with self.assertRaises(ValueError):
            self.ledger.regression_case(accepted["candidate_id"])

        with self.assertRaises(ValueError):
            self.ledger.capture(**{**self.capture, "observed": False})
        with self.assertRaises(ValueError):
            self.ledger.capture(**{**self.capture, "privacy_class": "private"})

