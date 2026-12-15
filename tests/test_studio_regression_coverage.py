"""The public Studio report-to-regression-test inventory (Studio #117), one file per report (Studio #194)."""

import json
import unittest
from pathlib import Path

from apps.issues import regression_coverage


ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "tests/studio_reports"

# The reports moved out of the old shared lists on Dec 13, 2026 (Studio #194). Never edit this list: every one of
# them must keep its file. New reports need only their own file; Studio's done gate checks those.
MIGRATED = (
    7, 9, 10, 11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 29, 31, 32, 33, 35, 36, 37, 38,
    39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 61, 62, 63, 64, 65, 66,
    67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93,
    94, 95, 96, 97, 99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116,
    117, 118, 119, 120, 121, 122, 124, 125, 126, 127, 128, 129, 130, 131, 133, 134, 135, 136, 137, 138, 139,
    140, 141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 156, 157, 158, 159, 160,
    161, 162, 163, 165, 167, 169, 170, 171, 172, 173, 174, 175, 176, 177, 178, 179, 180, 181, 182, 183, 184,
    185, 186, 187, 189, 190, 191, 192, 193, 195, 196, 197, 198, 199, 200, 201, 202, 207, 210
)


def rows():
    return regression_coverage.entries()


class StudioRegressionCoverageTests(unittest.TestCase):
    def test_each_report_file_is_well_formed_and_named_for_its_report(self):
        files = sorted(REPORTS.glob("*.json"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(file=path.name):
                row = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(row, dict)
                self.assertIsInstance(row.get("report"), int)
                self.assertEqual(path.name, f'{row["report"]:03d}.json')
                self.assertIn(row.get("kind"), {"test", "not_testable", "not_behavior"})
                self.assertLessEqual(set(row), {"report", "kind", "tests", "reason", "replacement_check"})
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

    def test_studio_194_every_migrated_report_keeps_its_file(self):
        self.assertEqual(len(MIGRATED), 184)
        self.assertEqual(list(MIGRATED), sorted(set(MIGRATED)))
        missing = [n for n in MIGRATED if not regression_coverage.has_disposition(n)]
        self.assertEqual(missing, [], "these reports lost their tests/studio_reports/NNN.json file")

    def test_studio_194_completed_list_and_table_come_from_the_files(self):
        numbers = regression_coverage.completed()
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertLessEqual(set(MIGRATED), set(numbers))
        table = regression_coverage.render_coverage(rows())
        self.assertEqual(table.count("\n| #"), len(numbers))
        for row in rows():
            self.assertIn(f'| #{row["report"]} | `{row["kind"]}` |', table)

    def test_studio_194_no_shared_list_or_hand_edited_table(self):
        self.assertFalse((ROOT / "tests/studio_regressions.json").exists())
        self.assertFalse((ROOT / "tests/studio_completed_reports.json").exists())
        page = (ROOT / "docs/studio_regression_coverage.md").read_text(encoding="utf-8")
        self.assertNotIn("| #", page)
        self.assertIn("scripts/studio_regression_coverage.py", page)

    def test_studio_194_a_report_without_a_file_has_no_disposition(self):
        self.assertFalse(regression_coverage.has_disposition(999999))
        self.assertFalse(regression_coverage.has_disposition("not a number"))
        self.assertIsNone(regression_coverage.read(MIGRATED[0], folder=ROOT / "docs"))


if __name__ == "__main__":
    unittest.main()
