"""The public Studio report-to-regression-test inventory (Studio #117)."""

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "tests/studio_regressions.json"
COMPLETED = ROOT / "tests/studio_completed_reports.json"
COVERAGE = ROOT / "docs/studio_regression_coverage.md"


def rows():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def render_coverage(entries):
    lines = [
        "# Studio regression coverage",
        "",
        "Generated from `tests/studio_regressions.json`. Edit the manifest, then update this table.",
        "",
        "| Report | Disposition | Protection |",
        "| ---: | --- | --- |",
    ]
    for row in entries:
        if row["kind"] == "test":
            protection = "<br>".join(f"`{name}`" for name in row["tests"])
        elif row["kind"] == "not_testable":
            protection = f'{row["reason"]} Replacement: {row["replacement_check"]}'
        else:
            protection = row["reason"]
        lines.append(f'| #{row["report"]} | `{row["kind"]}` | {protection} |')
    return "\n".join(lines) + "\n"


class StudioRegressionCoverageTests(unittest.TestCase):
    def test_manifest_is_well_formed_and_ordered(self):
        entries = rows()
        reports = [row.get("report") for row in entries]
        self.assertEqual(reports, sorted(set(reports)))
        for row in entries:
            self.assertIn(row.get("kind"), {"test", "not_testable", "not_behavior"})
            if row["kind"] == "test":
                self.assertTrue(row.get("tests"))
                marker = f'test_studio_{row["report"]:03d}_'
                self.assertTrue(any(marker in name for name in row["tests"]), marker)
                self.assertNotIn("reason", row)
            else:
                self.assertTrue(row.get("reason"))
                if row["kind"] == "not_testable":
                    self.assertTrue(row.get("replacement_check"))

    def test_named_tests_exist(self):
        loader = unittest.defaultTestLoader
        for row in rows():
            for name in row.get("tests", []):
                with self.subTest(report=row["report"], test=name):
                    suite = loader.loadTestsFromName(name)
                    self.assertEqual(suite.countTestCases(), 1)
                    errors = [test for test in suite if isinstance(test, unittest.loader._FailedTest)]
                    self.assertEqual(errors, [], name)

    def test_every_audited_completed_report_has_a_disposition(self):
        completed = json.loads(COMPLETED.read_text(encoding="utf-8"))
        self.assertEqual(set(completed), {row["report"] for row in rows()})

    def test_coverage_page_is_generated_from_the_manifest(self):
        self.assertEqual(COVERAGE.read_text(encoding="utf-8"), render_coverage(rows()))


if __name__ == "__main__":
    unittest.main()
