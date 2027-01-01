"""Synthetic subscription conversations through Academy's real review routes."""
import json
import unittest
from unittest.mock import patch

from apps.academy import grader
from tests import test_academy_redesign as fixtures


def response(**fields):
    return dict(text=json.dumps(fields), provider="subscription", model="test")


def result(level, quote=""):
    return response(mastery=level, reason="Trace checked.", misconceptions=[], new_evidence=quote,
                    rubric_results={"Explain SSRF": "Met: server fetch",
                                    "Explain the trace.": "Met: destination" if level >= 2 else "Missing: destination"})


class DialogueTests(unittest.TestCase):
    tearDown = fixtures.AcademyRedesignTests.tearDown

    def setUp(self):
        fixtures.AcademyRedesignTests.setUp(self)
        self.cid = self.campaign["id"]
        self.sid = self.a["id"]
        self.original = "The server fetches the supplied address."
        mock = patch.object(grader, "subscription_turn", return_value=result(1))
        self.turn = mock.start()
        self.addCleanup(mock.stop)
        page = self.client.post(f"/academy/{self.cid}/chapter/{self.sid}/evidence",
                                data={"answer": self.original, "hints": 1})
        self.assertIn("Discuss / demonstrate understanding", page.text)
        self.url = page.url.path
        self.parent = int(self.url.split("/")[-1])
        self.turn.reset_mock()

    def submit(self, *answers):
        return self.client.post(self.url + "/assess", data={"answer": json.dumps(answers)})

    def test_tutor_then_independent_assessment(self):
        question = "Which destination could be exposed?"
        self.turn.side_effect = [response(question=question), response(question="Can you explain why?"),
                                 response(question="")]
        turns = []
        def ask():
            return self.client.post(self.url + "/discuss", json=turns).json()["question"]
        self.assertEqual(question, ask())
        context = self.turn.call_args.args[1]
        for text in (self.original, "Missing: destination", "Met: server fetch"):
            self.assertIn(text, context)
        turns.append(dict(question=question, reply="Internal services."))
        turns.append(dict(question=ask(), reply="The server can reach private addresses."))
        self.assertEqual("", ask())
        self.assertEqual(1, len(self.store.attempts(self.uid, self.cid, self.sid)))
        self.assertFalse(self.store.campaign(self.uid, self.cid)["skills"][1]["available"])
        self.turn.side_effect = None
        self.turn.return_value = result(2, "reach private addresses")
        page = self.submit(*(t["reply"] for t in turns))
        self.assertIn("Continue to next chapter", page.text)
        prompt = self.turn.call_args.args[1]
        self.assertNotIn(question, prompt)
        for text in (self.original, "Internal services.", "reach private addresses", "Met: server fetch"):
            self.assertIn(text, prompt)
        new = self.store.evidence_for(self.uid, self.cid, int(page.url.path.split("/")[-1]))
        self.assertEqual((self.parent, 1), (new["discussion_parent"], new["hints"]))
        self.assertNotIn(question, new["answer"])
        self.assertEqual(409, self.submit("Replay").status_code)
        self.assertEqual(2, len(self.store.attempts(self.uid, self.cid, self.sid)))
        self.assertEqual(4, self.turn.call_count)

    def test_insufficient_response_and_unsupported_pass(self):
        self.turn.return_value = result(1)
        page = self.submit("I am not sure.")
        self.assertIn("Below target", page.text)
        self.url = page.url.path
        self.turn.return_value = result(2, "Yes I agree")
        page = self.submit("Yes I agree")
        self.assertIn("Grade now", page.text)
        self.assertFalse(self.store.campaign(self.uid, self.cid)["skills"][1]["available"])

    def test_invented_quote_cannot_unlock(self):
        self.turn.return_value = result(2, "access to internal resources")
        page = self.submit("I would check the logs.")
        self.assertIn("Grade now", page.text)
        self.assertFalse(self.store.campaign(self.uid, self.cid)["skills"][1]["available"])

    def test_outage_and_retry(self):
        self.turn.return_value = None
        self.assertEqual(503, self.client.post(self.url + "/discuss", json=[]).status_code)
        page = self.submit("The destination is private.")
        self.assertIn("Grade now", page.text)
        self.turn.return_value = result(2, "destination is private")
        retry = self.client.post(page.url.path + "/grade")
        self.assertIn("Next chapter unlocked", retry.text)

    def test_owner_origin_and_input(self):
        self.assertEqual(400, self.submit(" ").status_code)
        self.assertEqual(400, self.submit({"question": "Tutor text"}).status_code)
        self.assertEqual(403, self.client.post(self.url + "/discuss", json=[],
                                              headers={"origin": "https://other.test"}).status_code)
        with patch.object(fixtures.routes, "get_current_user_id", return_value=self.other):
            self.assertEqual(404, self.submit("foreign").status_code)
            self.assertEqual(404, self.client.post(self.url + "/discuss", json=[]).status_code)
        self.turn.assert_not_called()
