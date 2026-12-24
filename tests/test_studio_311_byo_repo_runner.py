"""Studio #311 phase 3 local repository and authorized runner tests."""
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from apps.studio_demo.local_runner import JobSigner, LocalRepositoryRunner, RunnerRejected
from apps.studio_demo.policy import WorkspaceAccessDenied, WorkspaceContext
from apps.studio_demo.store import DemoStore, seed

class LocalRepositoryRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.repo = root / "disposable"
        self.repo.mkdir()
        subprocess.run(["git", "init"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "demo@example.invalid"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.name", "Synthetic Runner"], cwd=self.repo, check=True)
        (self.repo / "README.md").write_text("Hello demo\n", encoding="utf-8")
        (self.repo / "protected.txt").write_text("locked\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-m", "Synthetic fixture"], cwd=self.repo, check=True, capture_output=True)
        self.db = root / "studio.db"
        seed(self.db)
        self.owner = DemoStore(self.db, WorkspaceContext("sample-owner", 1))
        self.runner_store = DemoStore(self.db, WorkspaceContext("sample-runner", 1))
        self.repository_id = self.owner.add_repository("Disposable", str(self.repo.resolve()), ["protected.txt"])
        self.signer = JobSigner(b"synthetic-test-key-not-a-real-secret!!")
        self.clock = [1_000.0]
        self.runner = LocalRepositoryRunner(
            self.repo, root / "worktrees", self.signer, 1, self.db,
            emergency_stopped=self.owner.emergency_stopped, now=lambda: self.clock[0])

    def tearDown(self): self.tmp.cleanup()

    def payload(self, **updates):
        values = {"job_id": 1, "workspace_id": 1, "repository_path": str(self.repo.resolve()),
                  "relative_path": "README.md", "expected_text": "Hello demo",
                  "replacement_text": "Hello isolated Studio", "nonce": "one-time-job-1",
                  "issued_at": 990, "expires_at": 1_010,
                  "allow_egress": False, "protected_paths": ["protected.txt"]}
        values.update(updates)
        return values

    def test_authorized_runner_produces_reviewable_diff_and_audit(self):
        job_id = self.owner.queue_runner_job(self.repository_id, "Update greeting", "README.md", "Hello demo", "Hello isolated Studio", "one-time-job-1")
        claimed = self.runner_store.claim_runner_job(job_id, "synthetic-local-runner")
        payload = self.payload(job_id=job_id, nonce=claimed["nonce"])
        result = self.runner.execute(payload, self.signer.sign(payload))
        self.runner_store.finish_runner_job(job_id, "synthetic-local-runner", result.diff)
        self.assertIn("Hello isolated Studio", self.owner.runner_job(job_id)["result_diff"])
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "Hello demo\n")
        self.assertTrue(any(event["action"] == "runner_job.finished" for event in self.owner.audit()))
        self.runner.cleanup(result.worktree)

    def test_foreign_workspace_and_revoked_runner_cannot_claim(self):
        job_id = self.owner.queue_runner_job(self.repository_id, "Update", "README.md", "Hello", "Hi", "n2")
        foreign = DemoStore(self.db, WorkspaceContext("other-owner", 2))
        with self.assertRaises(WorkspaceAccessDenied): foreign.claim_runner_job(job_id, "synthetic-local-runner")
        self.owner.revoke_runner("synthetic-local-runner")
        with self.assertRaises(WorkspaceAccessDenied): self.runner_store.claim_runner_job(job_id, "synthetic-local-runner")

    def test_forged_replayed_traversal_protected_egress_and_sibling_jobs_fail(self):
        good = self.payload()
        bad_cases = [(good, "0" * 64), (self.payload(relative_path="../outside.txt"), None),
                     (self.payload(relative_path="protected.txt", expected_text="locked", replacement_text="open"), None),
                     (self.payload(allow_egress=True), None),
                     (self.payload(repository_path=str(Path(self.tmp.name) / "sibling")), None)]
        for payload, signature in bad_cases:
            with self.assertRaises((RunnerRejected, FileNotFoundError)):
                self.runner.execute(payload, signature or self.signer.sign(payload))
        result = self.runner.execute(good, self.signer.sign(good))
        self.runner.cleanup(result.worktree)
        with self.assertRaises(RunnerRejected): self.runner.execute(good, self.signer.sign(good))

    def test_replay_after_restart_expiry_foreign_workspace_and_stop_fail_before_worktree(self):
        good = self.payload()
        result = self.runner.execute(good, self.signer.sign(good))
        self.runner.cleanup(result.worktree)
        restarted = LocalRepositoryRunner(
            self.repo, Path(self.tmp.name) / "worktrees", self.signer, 1, self.db,
            emergency_stopped=self.owner.emergency_stopped, now=lambda: self.clock[0])
        cases = [good, self.payload(nonce="expired", expires_at=999),
                 self.payload(nonce="long-lived", issued_at=1_000, expires_at=1_301),
                 self.payload(nonce="backwards", issued_at=1_000, expires_at=1_000),
                 self.payload(nonce="foreign", workspace_id=2)]
        for payload in cases:
            with self.assertRaises(RunnerRejected):
                restarted.execute(payload, self.signer.sign(payload))
        self.owner.set_emergency_stop(True)
        stopped = self.payload(nonce="stopped")
        with self.assertRaises(RunnerRejected):
            restarted.execute(stopped, self.signer.sign(stopped))
        self.assertEqual([], list((Path(self.tmp.name) / "worktrees").glob("job-*")))

    def test_nonce_is_claimed_before_concurrent_repository_work(self):
        start = threading.Barrier(2)
        runners = [
            LocalRepositoryRunner(
                self.repo, Path(self.tmp.name) / f"worktrees-{index}", self.signer, 1, self.db,
                emergency_stopped=self.owner.emergency_stopped, now=lambda: self.clock[0])
            for index in range(2)
        ]
        payload = self.payload(nonce="concurrent-one-time-job")

        def execute(runner):
            start.wait()
            try:
                return runner.execute(payload, self.signer.sign(payload))
            except RunnerRejected as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(execute, runners))
        results = [outcome for outcome in outcomes if not isinstance(outcome, Exception)]
        rejected = [outcome for outcome in outcomes if isinstance(outcome, RunnerRejected)]
        self.assertEqual(1, len(results))
        self.assertEqual(1, len(rejected))
        self.assertIn("Replayed", str(rejected[0]))
        for runner, outcome in zip(runners, outcomes):
            if not isinstance(outcome, Exception):
                runner.cleanup(outcome.worktree)

    def test_symlink_escape_is_rejected_when_supported(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        link = self.repo / "link.txt"
        try: link.symlink_to(outside)
        except OSError: self.skipTest("Symlinks are unavailable")
        subprocess.run(["git", "add", "link.txt"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-m", "Synthetic link"], cwd=self.repo, check=True, capture_output=True)
        payload = self.payload(relative_path="link.txt", expected_text="private", replacement_text="changed")
        with self.assertRaises(RunnerRejected): self.runner.execute(payload, self.signer.sign(payload))
        self.assertEqual(outside.read_text(encoding="utf-8"), "private")

if __name__ == "__main__": unittest.main()
