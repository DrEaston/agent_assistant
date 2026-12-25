import importlib.util
import unittest
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / ".github" / "scripts" / "should_deploy.py"
SPEC = importlib.util.spec_from_file_location("should_deploy", SCRIPT)
should_deploy = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(should_deploy)


class Studio273DeploySkipTests(unittest.TestCase):
    def test_studio_273_docs_tests_and_markdown_only_skip_deploy(self):
        paths = ["docs/deploy.md", "tests/test_deploy.py", "README.md", "apps/kitchen/NOTES.MD"]

        deploy, reason = should_deploy.deployment_decision("push", "a" * 40, paths)

        self.assertFalse(deploy)
        self.assertIn("only docs", reason)

    def test_studio_273_application_or_workflow_change_deploys(self):
        for path in ("api.py", ".github/workflows/ci.yml", "docs_helper.py"):
            with self.subTest(path=path):
                deploy, _ = should_deploy.deployment_decision("push", "a" * 40, [path])
                self.assertTrue(deploy)

    def test_studio_273_queued_run_keeps_earlier_undeployed_application_change(self):
        # A superseded pending run may never deploy api.py. Comparing the live
        # revision through the current docs merge must still include that file.
        deploy, _ = should_deploy.deployment_decision(
            "push", "live123", ["api.py", "docs/later-merge.md"]
        )
        self.assertTrue(deploy)

    def test_studio_273_failed_run_keeps_earlier_undeployed_application_change(self):
        # A failed deploy leaves the old revision live, so its full range still
        # contains the application change on the next otherwise skippable run.
        deploy, _ = should_deploy.deployment_decision(
            "push", "live123", ["core/feature.py", "tests/test_feature.py"]
        )
        self.assertTrue(deploy)

    def test_studio_273_manual_and_uncertain_runs_deploy_fail_safe(self):
        cases = [
            ("workflow_dispatch", "", None),
            ("push", "", None),
            ("push", "0" * 40, None),
            ("push", "a" * 40, None),
        ]
        for event, before, paths in cases:
            with self.subTest(event=event, before=before):
                deploy, _ = should_deploy.deployment_decision(event, before, paths)
                self.assertTrue(deploy)

    def test_studio_273_automerge_dispatch_can_skip_but_manual_dispatch_cannot(self):
        deploy, reason = should_deploy.deployment_decision(
            "workflow_dispatch",
            "a" * 40,
            ["docs/deploy.md", "tests/test_deploy.py"],
            skip_eligible=True,
        )
        self.assertFalse(deploy)
        self.assertIn("only docs", reason)

        deploy, reason = should_deploy.deployment_decision(
            "workflow_dispatch",
            "a" * 40,
            ["docs/deploy.md"],
            skip_eligible=False,
        )
        self.assertTrue(deploy)
        self.assertIn("fail-safe", reason)

    def test_studio_273_automerge_marks_its_dispatch_skip_eligible(self):
        workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "automerge.yml").read_text()
        self.assertIn("gh workflow run deploy.yml --ref main -f skip_eligible=true", workflow)
        self.assertIn('gh run list --workflow deploy.yml --branch main --commit "$MERGE_SHA"', workflow)


if __name__ == "__main__":
    unittest.main()
