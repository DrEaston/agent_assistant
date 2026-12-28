import unittest
from unittest import mock

from apps.issues import routes


class Notes:
    def __init__(self, items):
        self.items = items

    def posted(self, user_id):
        return self.items


class Studio228Tests(unittest.TestCase):
    def test_studio_228_question_about_held_pull_request_gets_merge_button(self):
        notes = Notes([{"kind": "merge", "key": "merge:521", "url": "/apps/issues/merges/521"},
                       {"kind": "merge", "key": "merge:600", "url": "/apps/issues/merges/600"}])
        with mock.patch.object(routes, "_notify", return_value=notes):
            self.assertEqual(routes._held_merge_numbers("Please merge #521 (it changes automerge)", 1), [521])
            self.assertEqual(routes._held_merge_numbers("No pull request here, see #99", 1), [])

    def test_studio_228_merging_answers_the_question(self):
        notes = Notes([{"kind": "merge", "key": "merge:521", "url": "/apps/issues/merges/521"}])
        store = mock.Mock()
        store.open_questions.return_value = [{"id": 98, "question": "Merge #521?"}, {"id": 5, "question": "Other?"}]
        with mock.patch.object(routes, "_notify", return_value=notes), \
                mock.patch.object(routes, "store", return_value=store), \
                mock.patch.object(routes, "answer_question") as answer:
            routes.answer_merge_questions(521, 1)
        answer.assert_called_once_with(98, "Merged #521", 1, by="github")


if __name__ == "__main__":
    unittest.main()
