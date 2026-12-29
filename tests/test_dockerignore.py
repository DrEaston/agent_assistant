import fnmatch
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def ignored(path, patterns):
    path = path.replace("\\", "/")
    excluded = False
    for pattern in patterns:
        rule = pattern.removeprefix("!")
        if fnmatch.fnmatch(path, rule + "*" if rule.endswith("/") else rule):
            excluded = not pattern.startswith("!")
    return excluded


class DockerIgnoreTests(unittest.TestCase):
    def test_non_runtime_sources_are_excluded(self):
        patterns = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                    if line.strip() and not line.startswith("#")]
        for expected in ("tests/example.py", ".github/workflows/ci.yml", "docs/example.md", "scripts/example.py"):
            self.assertTrue(ignored(expected, patterns), expected)

    def test_all_tracked_runtime_files_remain_in_build_context(self):
        patterns = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                    if line.strip() and not line.startswith("#")]
        tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        runtime_files = [path for path in tracked if path == "api.py" or path == "database.py" or
                         path == "scripts/kiwi_review/index.html" or
                         path.startswith(("apps/", "core/", "templates/"))]
        excluded = [path for path in runtime_files if ignored(path, patterns)]
        self.assertEqual(excluded, [])


if __name__ == "__main__":
    unittest.main()
