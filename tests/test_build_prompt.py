import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class BuildPromptTests(unittest.TestCase):
    def test_prompt_has_the_reply_format_the_script_reads(self):
        text = (ROOT / "docs/build_prompt.md").read_text()
        self.assertIn(".dieter-reply.json", text)
        for key in ("reply", "pull_request", "title", "what"):
            self.assertIn(f'"{key}"', text)
        self.assertIn(".dieter-chat.json", text)
        script = (ROOT / ".github/scripts/dieter_chat.py").read_text()
        self.assertIn(".dieter-reply.json", script)

    def test_prompt_is_not_tied_to_one_model(self):
        text = (ROOT / "docs/build_prompt.md").read_text()
        self.assertNotIn("You're Claude Code", text)

    def test_studio_139_structured_phases_continue_in_one_run(self):
        text = (ROOT / "docs/build_prompt.md").read_text()
        self.assertIn("phases_completed", text)
        self.assertIn("next_phase", text)
        self.assertIn("same branch and pull request", text)

    def test_studio_fixes_require_report_numbered_regression_coverage(self):
        for path in (ROOT / "docs/build_prompt.md", ROOT / "docs/claude_runs.md"):
            text = path.read_text()
            self.assertIn("test_studio_NNN_", text, path)
            self.assertIn("tests/studio_reports/NNN.json", text, path)
            self.assertNotIn("tests/studio_regressions.json", text, path)
            self.assertIn("not_testable", text, path)

    def test_the_claude_workflow_follows_the_shared_prompt(self):
        workflow = (ROOT / ".github/workflows/claude-chat.yml").read_text()
        self.assertIn("docs/build_prompt.md", workflow)
        self.assertNotIn("Never commit .dieter-chat.json", workflow)  # no second copy to drift

    def test_other_repo_prompt_matches_the_workflow_template(self):
        norm = lambda t: " ".join(t.split())
        doc = norm((ROOT / "docs/build_prompt_repo.md").read_text().split("\n---\n", 1)[1])
        template = norm((ROOT / "scripts/claude-build.yml").read_text())
        self.assertNotIn("You're Claude Code", doc)
        self.assertIn(doc[doc.index("Read .dieter-chat.json"):], template)


if __name__ == "__main__":
    unittest.main()
