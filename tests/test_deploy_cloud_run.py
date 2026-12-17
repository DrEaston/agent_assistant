"""Safety checks for the Cloud Run deployment helper."""

from pathlib import Path
import unittest


class DeployCloudRunTests(unittest.TestCase):
    def test_studio_266_existing_openai_secret_gets_no_new_version(self):
        script = (Path(__file__).parents[1] / "scripts" / "deploy_cloud_run.ps1").read_text()
        self.assertNotIn("secrets versions add", script)
        self.assertIn("if ($secretDescribeExitCode -ne 0 -and $openAiApiKey)", script)
        self.assertIn("secrets create $OpenAiSecretName --replication-policy automatic --data-file", script)


if __name__ == "__main__":
    unittest.main()
