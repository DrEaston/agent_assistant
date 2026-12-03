"""Ask Dieter in coach view (apps/trainer/coach_chat.py): a coach the athlete gave full view asks about the athlete,
read-only; recovery check-ins yes, Memory no; sending a workout goes to the athlete's My coach."""

import unittest
import warnings
from types import SimpleNamespace as NS
from unittest import mock

from database import get_current_user_id


def script(*turns):
    turns, seen = list(turns), []

    def model_call(system, messages, tools, effort):
        seen.append({"system": system[0]["text"], "tools": [t["name"] for t in tools]})
        turn = turns.pop(0)
        if isinstance(turn, str):
            return NS(stop_reason="end_turn", content=[NS(type="text", text=turn)])
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", id=f"t{i}", name=name, input=args)
                                                   for i, (name, args) in enumerate(turn)])
    model_call.seen = seen
    return model_call


class CoachChatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import api
        cls.api = api

    def client_for(self, user):
        import secrets
        from datetime import datetime, timedelta
        from fastapi.testclient import TestClient
        session = secrets.token_urlsafe(16)
        self.api.db.create_session(user, self.api.hash_session_token(session),
                                   (datetime.utcnow() + timedelta(days=1)).isoformat())
        client = TestClient(self.api.app)
        client.cookies.set(self.api.SESSION_COOKIE_NAME, session)
        return client

    def make_user(self, name, role="member"):
        import uuid
        user = self.api.db.create_user(f"{name.lower()}-{uuid.uuid4().hex[:8]}@example.com", name, "x", role)
        conn = self.api.db.connect()
        conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (user,))
        conn.commit()
        return user

    def coach_viewing(self, coach_role="member"):
        athlete, coach_user = self.make_user("Owner"), self.make_user("Daniel", coach_role)
        conn = self.api.db.connect()
        conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (athlete,))
        conn.commit()
        owner, coach = self.client_for(athlete), self.client_for(coach_user)
        owner.post("/apps/trainer/my-coach/invite")
        token = owner.get("/apps/trainer/my-coach").text.split("/apps/trainer/coach-invite/")[1].split('"')[0]
        coach.post(f"/apps/trainer/coach-invite/{token}")
        link_id = owner.get("/apps/trainer/my-coach").text.split("/apps/trainer/coaching-links/")[1].split("/")[0]
        owner.post(f"/apps/trainer/coaching-links/{link_id}/full-view", data={"on": "1"})
        coach.post(f"/apps/trainer/athletes/{athlete}/view")
        return athlete, coach_user, owner, coach, link_id

    def test_a_coach_asks_about_the_athlete(self):
        athlete, coach_user, owner, coach, link_id = self.coach_viewing()
        seen = {}

        def fake_answer(db, athlete_id, text, history=(), page_url="", page_title="", model_call=None):
            seen.update(athlete=athlete_id, asker=get_current_user_id(), text=text)
            return {"reply": "Owner is at 296 of 626 this week.", "do": []}
        with mock.patch.object(self.api.trainer_coach_chat, "answer", side_effect=fake_answer):
            reply = coach.post("/api/dieter/action", json={"content": "how much can Owner run this week?",
                                                          "page_url": "/apps/trainer/week"}).json()
        self.assertEqual(reply["assistant_message"], "Owner is at 296 of 626 this week.")
        self.assertEqual((seen["athlete"], seen["asker"]), (athlete, coach_user))
        logged = self.api.db.connect().execute(
            "SELECT said FROM dieter_conversations WHERE user_id = ? ORDER BY id DESC LIMIT 1", (coach_user,)).fetchone()
        self.assertEqual(logged["said"], "(coach view: not saved)")

        # Full view off: no coach chat (and it doesn't answer about the athlete)
        owner.post(f"/apps/trainer/coaching-links/{link_id}/full-view")
        with mock.patch.object(self.api.trainer_coach_chat, "answer") as answer, \
                mock.patch.object(self.api, "dieter_action_route", return_value={"assistant_message": "own"}):
            coach.post("/api/dieter/action", json={"content": "hi", "page_url": "/apps/trainer/week"})
        answer.assert_not_called()

    def test_a_runner_coach_gets_only_the_coach_chat(self):
        from apps.trainer import invites
        athlete, coach_user, owner, coach, _ = self.coach_viewing(coach_role=invites.RUNNER_ROLE)
        with mock.patch.object(self.api.trainer_coach_chat, "answer",
                               return_value={"reply": "About Owner.", "do": []}):
            ok = coach.post("/api/dieter/action", json={"content": "q", "page_url": "/apps/trainer"})
        self.assertEqual(ok.json()["assistant_message"], "About Owner.")
        self.assertIn('id="ask-open"', coach.get("/apps/trainer/week").text)        # Ask Dieter shows
        self.assertNotIn('data-app="kitchen"', coach.get("/apps/trainer/week").text)  # no household menu
        coach.post("/apps/trainer/view-as/stop")
        refused = coach.post("/api/dieter/action", json={"content": "q", "page_url": "/apps/trainer"})
        self.assertNotEqual(refused.status_code, 200)  # not viewing: runners have no Ask Dieter

    def test_the_coach_chat_reads_as_the_athlete_and_never_memory(self):
        from apps.trainer import coach_chat
        from database import reset_current_user_id, set_current_user_id
        athlete, coach_user, owner, coach, _ = self.coach_viewing()
        token = set_current_user_id(coach_user)
        try:
            setup = coach_chat.setup(self.api.db, athlete)
            names = [s["name"] for ts in setup.toolsets for s in ts.list()]
            self.assertEqual(sorted(names), sorted(list(coach_chat.READ_TOOLS) + ["coach_send_workout"]))
            self.assertIsNone(setup.memory)
            self.assertNotIn("Recovery check-ins: when you've asked", setup.notes[0])
            self.assertIn("Owner", setup.notes[0])
            ran_as = []
            fake = NS(list=lambda user=None: [{"name": "trainer_recovery"}],
                      call=lambda name, args: ran_as.append(get_current_user_id()) or {"check_ins": []})
            coach_chat.AsAthlete(fake, athlete).call("trainer_recovery", {})
            self.assertEqual(ran_as, [athlete])
            self.assertEqual(get_current_user_id(), coach_user)
            claude = script([("coach_send_workout", {"date": "2026-12-10", "title": "Half of it",
                                                      "sets": [{"reps": 2, "metres": 1200, "intensity": "threshold"}]})],
                            "Sent.")
            with mock.patch("apps.trainer.coach.athlete_model", return_value={"cs": 4.5, "d_prime": 200,
                                                                              "vmax": 8.0, "easy": 3.4}):
                coach_chat.answer(self.api.db, athlete, "send Owner 2x1200 for the 10th", model_call=claude)
            self.assertNotIn("memory_", " ".join(claude.seen[0]["tools"]))
        finally:
            reset_current_user_id(token)
        sent = owner.get("/apps/trainer/my-coach").text
        self.assertIn("Half of it", sent)


if __name__ == "__main__":
    unittest.main()
