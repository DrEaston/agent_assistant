"""A Studio report's build that stops on a question for him puts it in For you, not only in the chat."""

import unittest
from unittest import mock

from core.chat import routes as chat_routes


class StuckQuestionTests(unittest.TestCase):
    def test_the_replys_own_question_wins(self):
        ask = chat_routes.stuck_question(
            {"pull_request": None}, "Long reply. Where should I start?",
            {"question": "Where should I start?", "options": ["All", "Reports first", " "], "recommended": "All",
             "context": "It's big."})
        self.assertEqual(ask, {"question": "Where should I start?", "options": ["All", "Reports first"],
                               "recommended": "All", "context": "It's big."})

    def test_a_recommendation_that_isnt_an_option_is_dropped(self):
        ask = chat_routes.stuck_question({}, "", {"question": "Which?", "options": ["A", "B"], "recommended": "C"})
        self.assertEqual(ask["recommended"], "")

    def test_a_reply_that_only_asks_in_its_text_still_asks(self):
        reply = ("I haven't built anything yet. Where should I start?\n1. All of it.\n2. Reports first.\n"
                 "Also, should pictures go to Media or stay on the report? I'd pick the report.")
        ask = chat_routes.stuck_question({"pull_request": None, "nothing_built": 0}, reply, None)
        self.assertEqual(ask["question"], "Also, should pictures go to Media or stay on the report?")

    def test_no_question_when_it_built_something_or_had_nothing_to_build(self):
        self.assertIsNone(chat_routes.stuck_question({"pull_request": 12}, "Done. Want more?", None))
        self.assertIsNone(chat_routes.stuck_question({"nothing_built": 1}, "Nothing to build. Anything else?", None))
        self.assertIsNone(chat_routes.stuck_question({}, "Done, all merged.", None))


class AskFromReplyTests(unittest.TestCase):
    def setUp(self):
        self.store = mock.Mock()
        self.store.questions.return_value = []
        self.store.ask.return_value = {"id": 9, "report_id": 74, "question": "Where should I start?"}
        self.issues = mock.Mock()
        self.issues.store.return_value = self.store
        patcher = mock.patch.dict("sys.modules", {"apps.issues.routes": self.issues})
        patcher.start()
        self.addCleanup(patcher.stop)
        import apps.issues
        patch_attr = mock.patch.object(apps.issues, "routes", self.issues, create=True)
        patch_attr.start()
        self.addCleanup(patch_attr.stop)

    def build(self, **extra):
        return {"id": 71, "user_id": 1, "report_id": 74, "pull_request": None, "nothing_built": 0, **extra}

    def test_it_goes_on_the_report_and_in_for_you(self):
        q = chat_routes._ask_from_report_reply(self.build(), "Where should I start?",
                                               {"question": "Where should I start?", "options": ["A", "B"]})
        self.assertEqual(q["id"], 9)
        self.store.ask.assert_called_once_with(74, "Where should I start?", ["A", "B"], "", "", "claude")
        self.issues.post_question.assert_called_once_with(self.store.ask.return_value, 1)

    def test_the_same_open_question_isnt_asked_twice(self):
        self.store.questions.return_value = [{"open": True, "question": "Where should I start?"}]
        self.assertIsNone(chat_routes._ask_from_report_reply(self.build(), "Where should I start?", None))
        self.store.ask.assert_not_called()

    def test_a_built_pull_request_asks_nothing(self):
        self.assertIsNone(chat_routes._ask_from_report_reply(self.build(pull_request=5), "Done. More?", None))
        self.store.ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
