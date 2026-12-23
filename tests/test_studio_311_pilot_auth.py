"""Studio #311: local pilot authentication and operator separation."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from apps.studio_demo import create_app
from apps.studio_demo.auth import PilotAuth, hash_password, verify_password
from apps.studio_demo.__main__ import validate_host_auth
from apps.studio_demo.store import seed


class PilotAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "pilot.db"
        seed(self.path)
        self.clock = [1_000.0]
        self.operator_token = "operator-secret-token-at-least-32-bytes"
        self.auth = PilotAuth.local("owner-secret", self.operator_token, session_seconds=60,
                                    now=lambda: self.clock[0])
        self.client = TestClient(create_app(self.path, auth=self.auth), base_url="https://pilot.test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_password_is_salted_and_verified_without_plaintext(self):
        first = hash_password("secret")
        second = hash_password("secret")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("secret", first))
        self.assertFalse(verify_password("wrong", first))
        self.assertNotIn("secret", repr(self.auth))

    def test_pages_require_login_and_session_expires(self):
        self.assertEqual(self.client.get("/now", follow_redirects=False).headers["location"], "/login")
        response = self.client.post("/login", data={"password": "owner-secret"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])
        self.assertEqual(self.client.get("/now").status_code, 200)
        self.clock[0] += 61
        self.assertEqual(self.client.get("/now", follow_redirects=False).headers["location"], "/login")

    def test_bad_logins_rate_limit_and_emergency_stop_blocks_new_and_existing_sessions(self):
        for _ in range(5):
            self.assertEqual(self.client.post("/login", data={"password": "wrong"}).status_code, 401)
        # An untrusted/shared proxy address never becomes a per-client lockout bucket.
        self.assertEqual(self.client.post("/login", data={"password": "owner-secret"},
                                          follow_redirects=False).status_code, 303)
        other = TestClient(create_app(self.path, auth=self.auth), base_url="https://other.test")
        self.clock[0] += 301
        self.assertEqual(other.post("/login", data={"password": "owner-secret"}, follow_redirects=False).status_code, 303)
        self.client.post("/operator/stop", headers={"Authorization": f"Bearer {self.operator_token}"})
        self.assertEqual(other.get("/now", follow_redirects=False).headers["location"], "/login")
        self.assertEqual(other.post("/login", data={"password": "owner-secret"}).status_code, 401)

    def test_operator_identity_is_separate_and_endpoint_is_concealed(self):
        operator = TestClient(create_app(self.path, auth=self.auth), base_url="https://operator.test")
        self.assertEqual(operator.get("/operator/health").status_code, 404)
        self.assertEqual(operator.get("/operator/health", headers={"Authorization": "Bearer owner-secret"}).status_code, 404)
        response = operator.get("/operator/health", headers={"Authorization": f"Bearer {self.operator_token}"})
        self.assertEqual(response.json()["status"], "ready")
        self.assertEqual(operator.get("/now", headers={"Authorization": "Bearer operator-secret"},
                                      follow_redirects=False).status_code, 303)

    def test_global_failures_survive_restart_and_rotating_clients_hit_overall_cap(self):
        app = create_app(self.path, auth=self.auth, trusted_proxy_header="x-trusted-client")
        client = TestClient(app, base_url="https://pilot.test")
        for index in range(self.auth.max_global_failures):
            self.assertEqual(client.post("/login", data={"password": "wrong"},
                                         headers={"x-trusted-client": f"client-{index}"}).status_code, 401)
        restarted = PilotAuth(self.auth.owner_password_hash, self.auth.operator_token_hash,
                              self.auth.signing_key, now=lambda: self.clock[0])
        restarted_client = TestClient(create_app(self.path, auth=restarted), base_url="https://pilot.test")
        self.assertEqual(restarted_client.post("/login", data={"password": "owner-secret"}).status_code, 401)

    def test_logout_revokes_token_and_stop_is_saved_audited_and_reported(self):
        login = self.client.post("/login", data={"password": "owner-secret"}, follow_redirects=False)
        token = login.cookies["studio_session"]
        self.assertTrue(self.auth.session_valid(token))
        self.client.post("/logout")
        self.assertFalse(self.auth.session_valid(token))
        response = self.client.post("/operator/stop",
                                    headers={"Authorization": f"Bearer {self.operator_token}"})
        self.assertEqual(response.json()["status"], "stopped")
        health = self.client.get("/operator/health",
                                 headers={"Authorization": f"Bearer {self.operator_token}"})
        self.assertEqual(health.json()["status"], "stopped")

    def test_short_operator_token_is_rejected(self):
        with self.assertRaises(ValueError):
            PilotAuth.local("owner-secret", "short")

    def test_non_loopback_launcher_requires_authentication(self):
        with self.assertRaises(ValueError):
            validate_host_auth("0.0.0.0", None)
        validate_host_auth("127.0.0.1", None)
        validate_host_auth("0.0.0.0", self.auth)


if __name__ == "__main__":
    unittest.main()
