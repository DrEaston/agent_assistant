import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scripts import ask_deeter_companion


class AskDeeterCompanionTests(unittest.TestCase):
    def test_token_defaults_to_protected_environment(self):
        captured = {}
        with patch.dict(os.environ, {"DIETER_DEVICE_TOKEN": "device-secret"}), patch.object(
            sys, "argv", ["ask_deeter_companion.py", "--url", "https://example.test", "--model", "gpt-test",
                         "--billing-evidence", "subscription", "--once"]
        ), patch.object(ask_deeter_companion, "work_once", side_effect=lambda *args: captured.setdefault("args", args)):
            ask_deeter_companion.main()
        self.assertEqual("device-secret", captured["args"][1])

    def test_installer_does_not_put_token_on_command_line(self):
        installer = Path("scripts/install_ask_deeter_companion.ps1").read_text(encoding="utf-8")
        self.assertIn("DIETER_DEVICE_TOKEN", installer)
        self.assertNotIn("--token", installer)
        self.assertIn("read_device_token.ps1", installer)


if __name__ == "__main__":
    unittest.main()
