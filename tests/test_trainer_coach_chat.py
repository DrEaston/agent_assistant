"""Coach grants never open an athlete-scoped Ask Dieter session."""

import unittest
import warnings


class CoachChatBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def test_studio_143_retired_full_view_cookie_cannot_open_coach_chat(self):
        import secrets
        import uuid
        from datetime import datetime, timedelta
        from fastapi.testclient import TestClient

        coach_id = self.api.db.create_user(
            f"coach-{uuid.uuid4().hex[:8]}@example.com", "Coach", "x", "member")
        conn = self.api.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (coach_id,))
        conn.commit()
        session = secrets.token_urlsafe(16)
        self.api.db.create_session(coach_id, self.api.hash_session_token(session),
                                   (datetime.utcnow() + timedelta(days=1)).isoformat())
        client = TestClient(self.api.app)
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        client.cookies.set("trainer_view_as", "1")

        self.assertEqual(client.post("/coach/view", data={"athlete_id": "1"}).status_code, 404)
        page = client.get("/apps/trainer")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Viewing", page.text)


if __name__ == "__main__":
    unittest.main()
