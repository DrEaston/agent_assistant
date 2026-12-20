import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from scripts import run_tests_parallel


ROOT = Path(__file__).resolve().parent.parent


class ParallelTestRunnerTests(unittest.TestCase):
    def _suite(self, files):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        tests = root / "sample_tests"
        tests.mkdir()
        (tests / "__init__.py").write_text("", encoding="utf-8")
        for name, source in files.items():
            (tests / name).write_text(textwrap.dedent(source), encoding="utf-8")
        self.addCleanup(temporary.cleanup)
        return tests

    def test_discovery_and_test_count_match_unittest(self):
        tests = self._suite({
            "test_one.py": """
                import unittest
                class One(unittest.TestCase):
                    def test_a(self): pass
                    def test_b(self): pass
            """,
            "test_two.py": """
                import unittest
                class Two(unittest.TestCase):
                    def test_c(self): pass
            """,
            "not_a_test.py": "raise AssertionError('must not import')",
        })
        serial = unittest.defaultTestLoader.discover(str(tests), top_level_dir=str(tests.parent))
        modules = run_tests_parallel.discover_modules(tests)
        parallel = run_tests_parallel.run_modules(modules, tests, workers=2)
        self.assertEqual(["test_one", "test_two"], modules)
        self.assertEqual(serial.countTestCases(), sum(result.tests for result in parallel))

    def test_cli_propagates_failures_errors_and_unittest_output(self):
        tests = self._suite({
            "test_bad.py": """
                import unittest
                class Bad(unittest.TestCase):
                    def test_failure(self): self.fail('broken assertion')
                    def test_error(self): raise RuntimeError('broken code')
            """,
        })
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_tests_parallel.py"),
             "--workers", "1", "--start-dir", str(tests)],
            text=True, capture_output=True, cwd=ROOT,
        )
        self.assertEqual(1, completed.returncode)
        self.assertIn("FAIL: test_failure", completed.stdout)
        self.assertIn("ERROR: test_error", completed.stdout)
        self.assertRegex(completed.stdout, r"Ran 2 tests in \d+\.\d{3}s")
        self.assertIn("FAILED (failures=1, errors=1)", completed.stdout)

        output = tests.parent / "test-output.txt"
        output.write_text(completed.stdout, encoding="utf-8")
        annotation = subprocess.run(
            [sys.executable, str(ROOT / ".github" / "scripts" / "annotate_failures.py"), str(output)],
            text=True, capture_output=True, cwd=ROOT, check=True,
        )
        self.assertGreaterEqual(len(re.findall(r"::error title=Test failure::", annotation.stdout)), 2)

    def test_concurrent_modules_get_separate_database_files(self):
        source = """
            import os
            import sqlite3
            import unittest
            class UsesDefaultDatabase(unittest.TestCase):
                def test_insert(self):
                    connection = sqlite3.connect(os.environ["DB_PATH"])
                    connection.execute("CREATE TABLE marker (name TEXT UNIQUE)")
                    connection.execute("INSERT INTO marker VALUES ('same value')")
                    connection.commit()
                    connection.close()
        """
        tests = self._suite({"test_first.py": source, "test_second.py": source})
        results = run_tests_parallel.run_modules(
            run_tests_parallel.discover_modules(tests), tests, workers=2
        )
        self.assertTrue(all(result.successful for result in results))
        self.assertEqual(2, sum(result.tests for result in results))


if __name__ == "__main__":
    unittest.main()
