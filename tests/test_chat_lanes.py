import unittest

from core.chat import lanes


class LabelTests(unittest.TestCase):
    def test_canonical_keys(self):
        self.assertEqual(lanes.label("claude"), "Claude")
        self.assertEqual(lanes.label("codex"), "Codex")
        self.assertEqual(lanes.label("deepseek"), "DeepSeek")
        self.assertEqual(lanes.label("antigravity"), "Antigravity")
        self.assertEqual(lanes.label("claude_duet"), "Claude Duet")

    def test_mixed_case_keys(self):
        self.assertEqual(lanes.label("DEEPSEEK"), "DeepSeek")
        self.assertEqual(lanes.label("Codex"), "Codex")
        self.assertEqual(lanes.label("Claude_Duet"), "Claude Duet")
        self.assertEqual(lanes.label("ANTIGRAVITY"), "Antigravity")

    def test_whitespace_padded_keys(self):
        self.assertEqual(lanes.label(" DeepSeek "), "DeepSeek")
        self.assertEqual(lanes.label(" claude_duet "), "Claude Duet")
        self.assertEqual(lanes.label("\tclaude\n"), "Claude")
        self.assertEqual(lanes.label("  CODEX  "), "Codex")

    def test_mixed_case_and_whitespace(self):
        self.assertEqual(lanes.label("  dEePsEeK  "), "DeepSeek")
        self.assertEqual(lanes.label(" CLAUDE_DUET "), "Claude Duet")

    def test_unknown_keys(self):
        self.assertEqual(lanes.label(" custom_lane "), "Custom Lane")
        self.assertEqual(lanes.label("mystery"), "Mystery")
        self.assertEqual(lanes.label("some-other"), "Some-Other")

    def test_empty_and_none(self):
        self.assertEqual(lanes.label(""), "")
        self.assertEqual(lanes.label(None), "")
        self.assertEqual(lanes.label("   "), "")


if __name__ == "__main__":
    unittest.main()
