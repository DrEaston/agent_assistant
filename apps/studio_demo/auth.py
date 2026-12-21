"""Credential-free-in-repository authentication boundary for a future pilot."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Return a portable PBKDF2 verifier; plaintext is never retained."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except (ValueError, TypeError):
        return False


@dataclass
class PilotAuth:
    """One pilot identity plus a deliberately separate operator identity."""

    owner_password_hash: str
    operator_token_hash: str
    signing_key: bytes = field(repr=False)
    session_seconds: int = 900
    max_failures: int = 5
    failure_window_seconds: int = 300
    emergency_stopped: bool = False
    now: callable = time.time
    _failures: dict[str, list[float]] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def local(cls, owner_password: str, operator_token: str, **kwargs) -> "PilotAuth":
        return cls(hash_password(owner_password), hashlib.sha256(operator_token.encode()).hexdigest(),
                   secrets.token_bytes(32), **kwargs)

    def login(self, password: str, client: str) -> str | None:
        current = self.now()
        failures = [stamp for stamp in self._failures.get(client, [])
                    if current - stamp < self.failure_window_seconds]
        self._failures[client] = failures
        if self.emergency_stopped or len(failures) >= self.max_failures:
            return None
        if not verify_password(password, self.owner_password_hash):
            failures.append(current)
            return None
        self._failures.pop(client, None)
        expires = int(current + self.session_seconds)
        nonce = secrets.token_hex(12)
        payload = f"pilot-owner:{expires}:{nonce}"
        signature = hmac.new(self.signing_key, payload.encode(), hashlib.sha256).hexdigest()
        return f"{payload}:{signature}"

    def session_valid(self, token: str | None) -> bool:
        if not token or self.emergency_stopped:
            return False
        try:
            identity, expires, nonce, signature = token.split(":", 3)
            payload = f"{identity}:{expires}:{nonce}"
            expected = hmac.new(self.signing_key, payload.encode(), hashlib.sha256).hexdigest()
            return identity == "pilot-owner" and int(expires) >= self.now() and hmac.compare_digest(signature, expected)
        except (ValueError, TypeError):
            return False

    def operator_valid(self, token: str | None) -> bool:
        if not token:
            return False
        return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self.operator_token_hash)
