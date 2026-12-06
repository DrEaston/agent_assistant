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

    def test_the_claude_workflow_follows_the_shared_prompt(self):
        workflow = (ROOT / ".github/workflows/claude-chat.yml").read_text()
        self.assertIn("docs/build_prompt.md", workflow)
        self.assertNotIn("Never commit .dieter-chat.json", workflow)  # no second copy to drift


if __name__ == "__main__":
    unittest.main()
