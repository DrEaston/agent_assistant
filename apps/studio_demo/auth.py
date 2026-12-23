"""Credential-free-in-repository authentication boundary for a future pilot."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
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
    max_global_failures: int = 12
    failure_window_seconds: int = 300
    state_path: str | None = None
    now: callable = time.time
    _failures: dict[str, list[float]] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def local(cls, owner_password: str, operator_token: str, **kwargs) -> "PilotAuth":
        if len(operator_token.encode()) < 32:
            raise ValueError("Operator token must be at least 32 bytes")
        return cls(hash_password(owner_password), hashlib.sha256(operator_token.encode()).hexdigest(),
                   secrets.token_bytes(32), **kwargs)

    def bind_state(self, path: str) -> None:
        self.state_path = path
        with sqlite3.connect(path) as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS demo_auth_failures (
              client TEXT NOT NULL, happened_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS demo_auth_state (
              id INTEGER PRIMARY KEY CHECK (id = 1), session_generation INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO demo_auth_state (id) VALUES (1);
            """)

    def _state(self) -> sqlite3.Connection:
        if not self.state_path:
            raise RuntimeError("Pilot auth must be bound to durable state")
        return sqlite3.connect(self.state_path)

    def login(self, password: str, client: str) -> str | None:
        current = self.now()
        with self._state() as conn:
            conn.execute("DELETE FROM demo_auth_failures WHERE happened_at < ?",
                         (current - self.failure_window_seconds,))
            client_failures = conn.execute(
                "SELECT COUNT(*) FROM demo_auth_failures WHERE client = ?", (client,)
            ).fetchone()[0]
            global_failures = conn.execute("SELECT COUNT(*) FROM demo_auth_failures").fetchone()[0]
            if ((client != "global" and client_failures >= self.max_failures)
                    or global_failures >= self.max_global_failures):
                return None
            if not verify_password(password, self.owner_password_hash):
                conn.execute("INSERT INTO demo_auth_failures VALUES (?, ?)", (client, current))
                # Keep the durable store bounded even under rotating client keys.
                conn.execute("DELETE FROM demo_auth_failures WHERE rowid NOT IN "
                             "(SELECT rowid FROM demo_auth_failures ORDER BY happened_at DESC LIMIT ?)",
                             (self.max_global_failures,))
                return None
            conn.execute("DELETE FROM demo_auth_failures WHERE client = ?", (client,))
            generation = conn.execute(
                "SELECT session_generation FROM demo_auth_state WHERE id = 1"
            ).fetchone()[0]
        expires = int(current + self.session_seconds)
        nonce = secrets.token_hex(12)
        payload = f"pilot-owner:{expires}:{generation}:{nonce}"
        signature = hmac.new(self.signing_key, payload.encode(), hashlib.sha256).hexdigest()
        return f"{payload}:{signature}"

    def session_valid(self, token: str | None) -> bool:
        if not token:
            return False
        try:
            identity, expires, generation, nonce, signature = token.split(":", 4)
            payload = f"{identity}:{expires}:{generation}:{nonce}"
            expected = hmac.new(self.signing_key, payload.encode(), hashlib.sha256).hexdigest()
            with self._state() as conn:
                current_generation = conn.execute(
                    "SELECT session_generation FROM demo_auth_state WHERE id = 1"
                ).fetchone()[0]
            return (identity == "pilot-owner" and int(expires) >= self.now()
                    and int(generation) == current_generation
                    and hmac.compare_digest(signature, expected))
        except (ValueError, TypeError):
            return False

    def revoke_sessions(self) -> None:
        with self._state() as conn:
            conn.execute("UPDATE demo_auth_state SET session_generation = session_generation + 1 WHERE id = 1")

    def operator_valid(self, token: str | None) -> bool:
        if not token:
            return False
        return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self.operator_token_hash)
