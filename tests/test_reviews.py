import tempfile
import unittest

from core.reviews import Invalid, ReviewStore
from database import Database


class StructuredReviewStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(self.tmp.name + "/test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_sets_are_private_and_preserve_structured_proposals(self):
        store = ReviewStore(self.db)
        review_id = store.create(7, "studio", "60", "Check test answers", [
            {"prompt": "Which tool should handle this?", "proposed": {"tool": "search"}},
            {"prompt": "Keep the proposed route?", "proposed": True},
        ])
        self.assertIsNone(store.get(review_id, 8))
        saved = store.get(review_id, 7)
        self.assertEqual(saved["source_id"], "60")
        self.assertEqual(saved["items"][0]["proposed"], {"tool": "search"})
        self.assertEqual(saved["items"][1]["position"], 1)

    def test_review_is_resumable_and_records_keep_and_change(self):
        store = ReviewStore(self.db)
        review_id = store.put(7, "studio", "60", "Check answers", [
            {"prompt": "First", "proposed": "search"},
            {"prompt": "Second", "proposed": {"tool": "calendar"}},
        ])
        saved = store.decide(review_id, 7, store.get(review_id, 7)["items"][0]["id"], "keep")
        self.assertEqual(store.summary(saved)["decided"], 1)
        saved = store.decide(review_id, 7, saved["items"][1]["id"], "change", "use files")
        summary = store.summary(saved)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["items"][1]["changed"], "use files")
        with self.assertRaises(Invalid):
            store.decide(review_id, 8, summary["items"][0]["id"], "keep")

    def test_put_replaces_an_unfinished_set_for_the_same_source(self):
        store = ReviewStore(self.db)
        first = store.put(7, "studio", "60", "Old", [{"prompt": "Old", "proposed": 1}])
        second = store.put(7, "studio", "60", "New", [{"prompt": "New", "proposed": 2}])
        self.assertEqual(first, second)
        self.assertEqual(store.get(first, 7)["items"][0]["prompt"], "New")


if __name__ == "__main__":
    unittest.main()
