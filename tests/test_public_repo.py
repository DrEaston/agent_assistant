"""Private research results stay out of this public repository (Studio #150). Every result here is made up."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from apps.trainer import capstone_report

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_public_files", ROOT / "scripts" / "check_public_files.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                          capture_output=True, text=True, env=env)


class PublicRepoTests(unittest.TestCase):
    def test_studio_150_tracked_files_hold_no_private_results(self):
        if not (ROOT / ".git").exists():
            self.skipTest("not a git clone")
        self.assertEqual([], gate.check(ROOT), "This repository is public: see docs/public_repo_check.md.")

    def test_studio_150_synthetic_private_results_are_caught(self):
        made_up = {"h2": {"difference": 0.5}, "runs": 3}
        caught = {
            "docs/study_results/summary.md": b"nothing much",
            "docs/renamed.json": json.dumps(made_up).encode(),
            "docs/streams.json": b'{"activity": [{"heartrate": [100, 101]}]}',
            "docs/chart.svg": b"<svg></svg>",
            "docs/table.CSV": b"a,b\n1,2\n",
            "docs/notes.txt": b"SQLite format 3\x00...",
            "docs/plan.md": b"On past runs, recall was 0.12.",
            "docs/story.md": b"Internal draft. Do not publish this yet.",
            "projects.db": b"",
        }
        for path, content in caught.items():
            with self.subTest(path=path):
                self.assertTrue(gate.reason(path, content))
        fine = {
            "docs/plan.md": b"H1 passes when recall is at least 0.85.",
            "apps/x/static/icon.svg": b"<svg></svg>",
            "apps/kitchen/menu.json": b'{"dishes": [{"name": "Pie", "minutes": 40}]}',
            "apps/x/results/page.py": b"print(1)",
        }
        for path, content in fine.items():
            with self.subTest(path=path):
                self.assertIsNone(gate.reason(path, content))

    def test_capstone_files_are_caught_under_any_name_even_a_reviewed_one(self):
        self.assertEqual(gate.MARKER, capstone_report.MARKER)
        with tempfile.TemporaryDirectory() as tmp:
            capstone_report.write({"labels": {"easy": 2}, "leg_load_by_type": {"easy": {"median": 1.5, "runs": 2}},
                                   "h2": {}}, Path(tmp))
            files = list(Path(tmp).iterdir())
            self.assertGreater(len(files), 1)
            for file in files:
                self.assertTrue(gate.reason("docs/capstone_writeup.md", file.read_bytes()), file.name)

    def test_studio_150_hook_stops_the_commit(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp)
            git(repo, "init", "-q")
            (repo / "scripts").mkdir()
            (repo / "scripts" / "check_public_files.py").write_bytes((ROOT / "scripts/check_public_files.py").read_bytes())
            (repo / ".git/hooks").mkdir(exist_ok=True)
            hook = repo / ".git/hooks/pre-commit"
            hook.write_text("#!/bin/sh\necho kept > kept.txt\n")
            gate.install(repo)
            gate.install(repo)                                    # a second install changes nothing
            self.assertEqual(hook.read_text().count(">>> dieter public files check"), 1)

            (repo / "fine.md").write_text("A plan.")
            git(repo, "add", "fine.md")
            self.assertEqual(git(repo, "commit", "-qm", "fine").returncode, 0)
            self.assertTrue((repo / "kept.txt").exists())         # the hook that was there still runs

            (repo / "made_up.json").write_text('{"recall": 0.1234}')
            git(repo, "add", "made_up.json")
            (repo / "made_up.json").write_text("{}")              # cleaned on disk, but not in what's staged
            stopped = git(repo, "commit", "-qm", "result")
            self.assertNotEqual(stopped.returncode, 0)
            self.assertIn("made_up.json", stopped.stderr)
            self.assertNotIn("0.1234", stopped.stderr + stopped.stdout)
            self.assertEqual(git(repo, "rev-list", "--count", "HEAD").stdout.strip(), "1")


if __name__ == "__main__":
    unittest.main()
