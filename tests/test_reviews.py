import tempfile
import unittest

from core.reviews import ReviewStore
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


if __name__ == "__main__":
    unittest.main()
