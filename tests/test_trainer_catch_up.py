"""Pages don't wait for Strava or COROS (apps/trainer/routes.py catch_up): the look for new activities runs
alongside the page, one at a time."""

import threading
import time
import unittest
from unittest import mock

from apps.trainer import routes


class CatchUpTests(unittest.TestCase):
    def test_the_page_does_not_wait(self):
        release, calls = threading.Event(), []

        class SlowCoros:
            def due(self, user_id):
                return True

            def sync(self, user_id):
                calls.append(user_id)
                release.wait(5)

        class NoStrava:
            def status(self):
                return {"pending": 0}

        with mock.patch.object(routes, "get_current_user_id", return_value=7), \
                mock.patch.object(routes, "sync", return_value=NoStrava()), \
                mock.patch.object(routes, "coros_client", return_value=SlowCoros()):
            started = time.time()
            routes.catch_up()
            routes.catch_up()   # a second page while the first look is still going: no second look
            self.assertLess(time.time() - started, 0.5)
            for _ in range(50):
                if calls:
                    break
                time.sleep(0.02)
            release.set()
            for _ in range(50):
                if not routes._catching_up.locked():
                    break
                time.sleep(0.02)
        self.assertEqual(calls, [7])
        self.assertFalse(routes._catching_up.locked())

    def test_nothing_to_do_starts_nothing(self):
        class Idle:
            def due(self, user_id):
                return False

            def status(self):
                return {"pending": 0}

        with mock.patch.object(routes, "get_current_user_id", return_value=7), \
                mock.patch.object(routes, "sync", return_value=Idle()), \
                mock.patch.object(routes, "coros_client", return_value=Idle()), \
                mock.patch.object(routes.threading, "Thread") as thread:
            routes.catch_up()
        thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
