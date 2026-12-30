import unittest
from pathlib import Path


class CIWorkflowTests(unittest.TestCase):
    def test_ready_drafts_and_existing_pull_request_events_run_ci(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
        self.assertIn(
            "  pull_request:\n"
            "    types: [opened, synchronize, reopened, ready_for_review]\n",
            workflow.read_text(encoding="utf-8"),
        )
