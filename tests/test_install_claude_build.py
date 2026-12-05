"""The build workflow template and its installer (Studio #71). Nothing here touches GitHub."""

import os
import re
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


class InstallClaudeBuildTests(unittest.TestCase):
    def test_template_takes_only_a_build_number_and_hides_the_transcript(self):
        text = (ROOT / "scripts" / "claude-build.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^      (\w+):\n        description", text, re.M), ["build_id"])
        self.assertNotIn("show_full_output: true", text)
        self.assertIn("never print file contents", text)
        self.assertIn("secrets.DIETER_BUILD_TOKEN", text)

    def test_installer_refuses_a_bad_repo_name_and_missing_secrets(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("install_claude_build", ROOT / "scripts" / "install_claude_build.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with self.assertRaises(SystemExit):
            mod.main(["x", "not a repo"])
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as ctx:
            mod.main(["x", "Owner/some-repo"])
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN", str(ctx.exception))

    def test_wait_for_tests_is_short_in_another_repo(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("dieter_chat", ROOT / ".github" / "scripts" / "dieter_chat.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with mock.patch.dict(os.environ, {"DIETER_TESTS_WAIT_MINUTES": "0.0001"}), \
                mock.patch.object(mod.time, "sleep"), mock.patch.object(mod, "github", side_effect=OSError):
            self.assertEqual(mod.tests_result(1), "")


if __name__ == "__main__":
    unittest.main()
