import copy
import json
import unittest

from evals.shared import ReplayFixture, partition_results, run_shadow


def fixture():
    key = json.dumps({"arguments": {"id": "invented"}, "tool": "item_read"},
                     sort_keys=True, separators=(",", ":"))
    return {"schema": "shared-replay-v1", "fixture_id": "synthetic-239-shadow",
            "privacy_class": "synthetic", "clock": "2030-01-01T00:00:00Z", "seed": 239,
            "mcp": {key: {"status": "open"}}, "files": {"request.txt": "invented request"},
            "app_state": {"queue": ["invented"]}}


class Studio239ReplayShadowTests(unittest.TestCase):
    def test_studio_239_replay_is_deterministic_and_teardown_leaves_inputs_unchanged(self):
        source, original = fixture(), fixture()
        def behavior(box):
            return {"tool": box.mcp_call("item_read", {"id": "invented"}),
                    "file": box.read_file("request.txt"), "state": box.read_app_state("queue"),
                    "clock": box.now()}
        first = run_shadow(source, behavior, observed_baseline={"effects": []})
        self.assertEqual(first, run_shadow(source, behavior, observed_baseline={"effects": []}))
        self.assertEqual(original, source)
        self.assertFalse(first["observed"])
        self.assertTrue(first["divergence"]["effects_equal"])

    def test_studio_239_shadow_blocks_every_external_effect_and_records_divergence(self):
        for kind in ("write", "send", "delete", "deploy", "approve", "network"):
            result = run_shadow(fixture(), lambda box, kind=kind: box.effect(kind, {"id": "x"}),
                                observed_baseline={"effects": []})
            self.assertIn(f"denied {kind}", result["error"])
            self.assertEqual(kind, result["denied_effects"][0]["kind"])
            self.assertFalse(result["divergence"]["effects_equal"])
        result = run_shadow(fixture(), lambda box: box.mcp_call("unmocked_write"),
                            observed_baseline={"effects": []})
        self.assertEqual("network", result["denied_effects"][0]["kind"])

    def test_studio_239_results_cannot_mix_shadow_with_observed_or_unlabeled_records(self):
        shadow = run_shadow(fixture(), lambda box: {"answer": box.now()}, observed_baseline={"effects": []})
        observed = {"record_type": "observed_outcome", "observed": True, "outcome": "pass"}
        groups = partition_results([shadow, observed])
        self.assertEqual([observed], groups["observed"])
        self.assertEqual([shadow], groups["counterfactual_shadow"])
        with self.assertRaises(ValueError):
            partition_results([{"outcome": "pass"}])

    def test_studio_239_fixture_rejects_private_or_unversioned_inputs(self):
        with self.assertRaises(ValueError):
            ReplayFixture.from_dict({**fixture(), "privacy_class": "private"})
        with self.assertRaises(ValueError):
            ReplayFixture.from_dict({**fixture(), "schema": "unknown"})


if __name__ == "__main__":
    unittest.main()
