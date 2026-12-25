"""Studio #382: Ask Deeter's Deep checkbox names the model a deep question goes to."""

import os
import unittest
from unittest.mock import patch

from core import ui
from core.connector import agent


class DeepModelLabelTest(unittest.TestCase):
    def test_model_ids_read_as_names(self):
        self.assertEqual("Claude Sonnet", agent.model_label("claude-sonnet-5-5"))
        self.assertEqual("Claude Haiku", agent.model_label("claude-haiku-4-5"))
        self.assertEqual("Claude Opus", agent.model_label("claude-opus-5-6"))
        self.assertEqual("gpt-6-luna", agent.model_label("gpt-6-luna"))
        self.assertEqual("", agent.model_label(None))

    def test_label_follows_the_deep_model_setting(self):
        with patch.dict(os.environ, {"DIETER_CLAUDE_MODEL": ""}):
            self.assertEqual("Claude Sonnet", agent.deep_model_label())
        with patch.dict(os.environ, {"DIETER_CLAUDE_MODEL": "claude-opus-5-6"}):
            self.assertEqual("Claude Opus", agent.deep_model_label())
            self.assertEqual("Claude Opus", ui.deep_model_label())

    def test_dock_shows_deep_with_model_and_count(self):
        env = ui.templates()
        template = env.from_string(
            '{% set ai_allowance = allowance %}<span>Deep ({{ deep_model_label() }})'
            '{% if ai_allowance and ai_allowance.deep_daily_limit %} · {{ ai_allowance.deep_daily_remaining }}'
            '/{{ ai_allowance.deep_daily_limit }} today{% endif %}</span>')
        with patch.dict(os.environ, {"DIETER_CLAUDE_MODEL": ""}):
            self.assertEqual("<span>Deep (Claude Sonnet) · 2/3 today</span>",
                             template.render(allowance={"deep_daily_remaining": 2, "deep_daily_limit": 3}))
            self.assertEqual("<span>Deep (Claude Sonnet)</span>", template.render(allowance=None))

    def test_dock_template_uses_the_shared_label(self):
        dock = (ui.SHELL_DIR / "dock.html").read_text()
        self.assertIn("Deep ({{ deep_model_label()", dock)
        self.assertNotIn("Deep Help", dock)


if __name__ == "__main__":
    unittest.main()
