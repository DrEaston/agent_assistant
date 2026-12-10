import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location(
    "merge_gate", pathlib.Path(__file__).resolve().parent.parent / ".github/scripts/merge_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class MergeGateTests(unittest.TestCase):
    def test_current_tested_head_may_merge(self):
        self.assertIsNone(gate.decide({"headRefOid": "a", "labels": []}, "a", 0))

    def test_hold_blocks(self):
        self.assertIn("hold", gate.decide({"headRefOid": "a", "labels": [{"name": "hold"}]}, "a", 0))

    def test_new_commits_block(self):
        self.assertIn("newer", gate.decide({"headRefOid": "b", "labels": []}, "a", 0))

    def test_behind_main_blocks(self):
        self.assertIn("behind", gate.decide({"headRefOid": "a", "labels": []}, "a", 2))

    def test_unknown_blocks(self):
        self.assertIsNotNone(gate.decide({"headRefOid": "a", "labels": []}, "a", None))

    def test_behind_by_parses_and_fails_safe(self):
        self.assertEqual(gate.behind_by("x", run=lambda *a: (0, "3\n")), 3)
        self.assertIsNone(gate.behind_by("x", run=lambda *a: (1, "")))
        self.assertIsNone(gate.behind_by("x", run=lambda *a: (0, "oops")))


if __name__ == "__main__":
    unittest.main()
