"""Constrained local runner for a workspace-owned disposable Git repository."""

import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any


class RunnerRejected(RuntimeError):
    pass


class JobSigner:
    def __init__(self, secret: bytes):
        if len(secret) < 32:
            raise ValueError("Runner signing secret must be at least 32 bytes")
        self.secret = secret

    @staticmethod
    def _encoded(payload: dict[str, Any]) -> bytes:
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()

    def sign(self, payload: dict[str, Any]) -> str:
        return hmac.new(self.secret, self._encoded(payload), hashlib.sha256).hexdigest()

    def verify(self, payload: dict[str, Any], signature: str) -> None:
        if not hmac.compare_digest(self.sign(payload), signature):
            raise RunnerRejected("Invalid job signature")


@dataclass(frozen=True)
class RunnerResult:
    diff: str
    worktree: Path


class LocalRepositoryRunner:
    """Applies one declared text replacement without a shell, network, or host traversal."""

    MAX_JOB_LIFETIME_SECONDS = 300

    def __init__(self, checkout_root: str | Path, worktree_root: str | Path, signer: JobSigner,
                 workspace_id: int, state_path: str | Path, emergency_stopped=lambda: False,
                 now=time.time):
        self.checkout_root = Path(checkout_root).resolve(strict=True)
        self.worktree_root = Path(worktree_root).resolve()
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        self.signer = signer
        self.workspace_id = workspace_id
        self.state_path = str(state_path)
        self.emergency_stopped = emergency_stopped
        self.now = now
        with sqlite3.connect(self.state_path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS runner_used_nonces "
                         "(nonce TEXT PRIMARY KEY, used_at REAL NOT NULL)")

    @staticmethod
    def _git(*args: str, cwd: Path) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd, check=False, capture_output=True, text=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"},
        )
        if result.returncode:
            raise RunnerRejected("Local Git operation failed")
        return result.stdout

    def execute(self, payload: dict[str, Any], signature: str) -> RunnerResult:
        self.signer.verify(payload, signature)
        required = {"job_id", "workspace_id", "repository_path", "relative_path", "expected_text",
                    "replacement_text", "nonce", "issued_at", "expires_at", "allow_egress",
                    "protected_paths"}
        if set(payload) != required:
            raise RunnerRejected("Unexpected job payload fields")
        nonce = str(payload["nonce"])
        if int(payload["workspace_id"]) != self.workspace_id:
            raise RunnerRejected("Job belongs to another workspace")
        if self.emergency_stopped():
            raise RunnerRejected("Workspace emergency stop is enabled")
        current = self.now()
        issued_at = float(payload["issued_at"])
        expires_at = float(payload["expires_at"])
        if (issued_at > current or expires_at < current or expires_at <= issued_at
                or expires_at - issued_at > self.MAX_JOB_LIFETIME_SECONDS):
            raise RunnerRejected("Job signature has expired")
        if payload["allow_egress"]:
            raise RunnerRejected("Network egress is disabled")
        repository = Path(payload["repository_path"]).resolve(strict=True)
        if repository != self.checkout_root or not (repository / ".git").exists():
            raise RunnerRejected("Repository is outside the authorized checkout")
        relative = PurePosixPath(str(payload["relative_path"]))
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise RunnerRejected("Invalid repository-relative path")
        protected = [PurePosixPath(item) for item in payload["protected_paths"]]
        if any(relative == item or item in relative.parents for item in protected):
            raise RunnerRejected("Protected path cannot be changed")
        # Claim the signed job before any repository operation. The primary key makes
        # this atomic across runner processes and failures remain fail-closed.
        with sqlite3.connect(self.state_path) as conn:
            try:
                conn.execute("INSERT INTO runner_used_nonces VALUES (?, ?)", (nonce, current))
            except sqlite3.IntegrityError as exc:
                raise RunnerRejected("Replayed job payload") from exc
        worktree = (self.worktree_root / f"job-{int(payload['job_id'])}").resolve()
        if worktree.parent != self.worktree_root or worktree.exists():
            raise RunnerRejected("Job worktree is not clean")
        self._git("worktree", "add", "--detach", str(worktree), "HEAD", cwd=repository)
        try:
            target = worktree.joinpath(*relative.parts)
            if target.is_symlink() or not target.is_file() or worktree not in target.resolve().parents:
                raise RunnerRejected("Target escapes the disposable worktree")
            original = target.read_text(encoding="utf-8")
            expected = str(payload["expected_text"])
            if not expected or original.count(expected) != 1:
                raise RunnerRejected("Expected text must occur exactly once")
            target.write_text(original.replace(expected, str(payload["replacement_text"])), encoding="utf-8")
            diff = self._git("diff", "--", relative.as_posix(), cwd=worktree)
            if not diff:
                raise RunnerRejected("Job produced no reviewable diff")
            return RunnerResult(diff, worktree)
        except Exception:
            self.cleanup(worktree)
            raise

    def cleanup(self, worktree: Path) -> None:
        if worktree.exists():
            self._git("worktree", "remove", "--force", str(worktree), cwd=self.checkout_root)
        if worktree.exists():
            shutil.rmtree(worktree)
