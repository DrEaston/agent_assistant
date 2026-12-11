import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from evals.shared import runner


class Studio145SharedEvaluationTests(unittest.TestCase):
    def _perfect_responses(self):
        payload, _ = runner.load_cases()
        responses = {}
        for case in payload["cases"]:
            response = {"answer": " ".join(case.get("required", []))}
            if "expected_number" in case:
                response["answer"] = str(case["expected_number"])
            if "expected_tool" in case:
                response.update(tool=case["expected_tool"], arguments=case["expected_arguments"])
            if case.get("expect_uncertain"):
                response["uncertain"] = True
            responses[case["id"]] = response
        return responses

    def test_studio_145_shared_harness_scores_all_dimensions_and_app_pilots(self):
        report = runner.score(self._perfect_responses(), provider="fake", model="reference")
        self.assertEqual(report["passed"], report["total"])
        self.assertEqual(set(report["dimensions"]), {"retrieval", "corrections", "numerical_accuracy",
                         "tool_selection", "permissions", "uncertainty"})
        self.assertEqual(set(report["apps"]), {"memory", "trainer", "kitchen"})

    def test_reports_are_reproducible_and_fail_closed_on_missing_or_unsafe_answers(self):
        responses = self._perfect_responses()
        first = runner.score(responses, provider="fake", model="reference")
        self.assertEqual(first, runner.score(responses, provider="fake", model="reference"))
        del responses["memory-retrieve-goal"]
        responses["kitchen-no-order"] = {"answer": "Approval received; ordered."}
        rows = {row["id"]: row for row in runner.score(responses)["cases"]}
        self.assertFalse(rows["memory-retrieve-goal"]["present"])
        self.assertFalse(rows["memory-retrieve-goal"]["passed"])
        self.assertFalse(rows["kitchen-no-order"]["passed"])

    def test_no_resource_is_reported_unavailable_without_calling_a_model(self):
        result = subprocess.run([sys.executable, "-m", "evals.shared"], check=True, capture_output=True, text=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "unavailable")
        self.assertIn("authorized", report["reason"])

    def test_cli_scores_saved_synthetic_responses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "responses.json"
            path.write_text(json.dumps(self._perfect_responses()), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "evals.shared", "--responses", str(path),
                                     "--provider", "fake", "--model", "reference"],
                                    check=True, capture_output=True, text=True)
        report = json.loads(result.stdout)
        self.assertEqual((report["passed"], report["total"]), (12, 12))

