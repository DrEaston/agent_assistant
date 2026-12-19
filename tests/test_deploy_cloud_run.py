"""Safety checks for the Cloud Run deployment helper."""

from pathlib import Path
import unittest


class DeployCloudRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).parents[1]
        cls.script = (root / "scripts" / "deploy_cloud_run.ps1").read_text()
        cls.workflow = (root / ".github" / "workflows" / "deploy.yml").read_text()

    def test_studio_266_existing_openai_secret_gets_no_new_version(self):
        script = self.script
        self.assertNotIn("secrets versions add", script)
        self.assertIn("if ($secretDescribeExitCode -ne 0 -and $openAiApiKey)", script)
        self.assertIn("secrets create $OpenAiSecretName --replication-policy automatic --data-file", script)

    def test_production_deploys_pin_the_runtime_identity(self):
        account = "dieter-prod-runtime@recipes-442702.iam.gserviceaccount.com"
        self.assertIn(f"RUNTIME_SERVICE_ACCOUNT: {account}", self.workflow)
        self.assertIn('--service-account "$RUNTIME_SERVICE_ACCOUNT"', self.workflow)
        self.assertIn('if ($ServiceName -eq "dieter")', self.script)
        self.assertIn('throw "Production must run as', self.script)

    def test_production_credentials_are_secret_backed_without_plaintext_duplicates(self):
        mappings = {
            "CODEX_WORKER_TOKEN": ("dieter-codex-worker-token", "CodexWorkerTokenSecretName"),
            "STRAVA_CLIENT_SECRET": ("dieter-strava-client-secret", "StravaClientSecretName"),
            "SPOTIFY_CLIENT_SECRET": ("dieter-spotify-client-secret", "SpotifyClientSecretName"),
        }
        for env_name, (secret_name, parameter_name) in mappings.items():
            self.assertIn(f"{env_name}={secret_name}:latest", self.workflow)
            self.assertIn(f'Env = "{env_name}"', self.script)
            self.assertIn(f'Name = ${parameter_name}', self.script)
        removed = "DEMO_MODE,CODEX_WORKER_TOKEN,STRAVA_CLIENT_SECRET,SPOTIFY_CLIENT_SECRET"
        self.assertIn(f'--remove-env-vars "{removed}"', self.workflow)
        self.assertIn('"--set-env-vars", $envVars', self.script)
        self.assertIn(
            '"projects/${PROJECT_ID}/secrets/${secret}/versions/latest"',
            self.workflow,
        )
        self.assertNotIn(
            'secrets versions describe latest --secret "$secret"',
            self.workflow,
        )
        self.assertIn("secrets versions describe latest --secret $requiredSecret.Name", self.script)

    def test_production_never_inherits_demo_mode(self):
        self.assertNotIn("$env:DEMO_MODE", self.script)
        self.assertIn('--remove-env-vars "DEMO_MODE,', self.workflow)
        self.assertIn('"--set-env-vars", $envVars', self.script)


if __name__ == "__main__":
    unittest.main()
