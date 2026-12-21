"""Studio #311: local pilot authentication and operator separation."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from apps.studio_demo import create_app
from apps.studio_demo.auth import PilotAuth, hash_password, verify_password
from apps.studio_demo.store import seed


class PilotAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "pilot.db"
        seed(self.path)
        self.clock = [1_000.0]
        self.auth = PilotAuth.local("owner-secret", "operator-secret", session_seconds=60,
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
        self.assertEqual(self.client.post("/login", data={"password": "owner-secret"}).status_code, 401)
        other = TestClient(create_app(self.path, auth=self.auth), base_url="https://other.test")
        self.clock[0] += 301
        self.assertEqual(other.post("/login", data={"password": "owner-secret"}, follow_redirects=False).status_code, 303)
        self.auth.emergency_stopped = True
        self.assertEqual(other.get("/now", follow_redirects=False).headers["location"], "/login")
        self.assertEqual(other.post("/login", data={"password": "owner-secret"}).status_code, 401)

    def test_operator_identity_is_separate_and_endpoint_is_concealed(self):
        operator = TestClient(create_app(self.path, auth=self.auth), base_url="https://operator.test")
        self.assertEqual(operator.get("/operator/health").status_code, 404)
        self.assertEqual(operator.get("/operator/health", headers={"Authorization": "Bearer owner-secret"}).status_code, 404)
        response = operator.get("/operator/health", headers={"Authorization": "Bearer operator-secret"})
        self.assertEqual(response.json()["status"], "ready")
        self.assertEqual(operator.get("/now", headers={"Authorization": "Bearer operator-secret"},
                                      follow_redirects=False).status_code, 303)


if __name__ == "__main__":
    unittest.main()
