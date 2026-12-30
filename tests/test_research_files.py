"""Studio research verification uses only disposable, generated data."""

import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.issues.research_files import _hash_stream, verify_output


class ResearchFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.token = "b" * 48
        reference = hashlib.sha256(self.token.encode()).hexdigest()
        self.path = self.tmp / f"7-{reference}-dataset"

    def check(self, **overrides):
        options = dict(root=self.tmp, build=7, attempt=self.token, kind="dataset",
                       max_bytes=10, timeout_seconds=10)
        return verify_output(**{**options, **overrides})

    def test_only_local_keys_and_explicit_budgets_before_open(self):
        with patch("apps.issues.research_files._open_local") as opener:
            for invalid in (dict(build=True), dict(build=-1), dict(build=2**63),
                            dict(attempt=".." + "b"*46), dict(attempt="f"*47),
                            dict(kind="../dataset"), dict(kind="dataset:other"),
                            dict(max_bytes=True), dict(max_bytes=0), dict(timeout_seconds=0),
                            dict(timeout_seconds=float("inf"))):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError), self.check(**invalid):
                    self.fail("unexpected open")
            opener.assert_not_called()

    def test_handoff_readers_keep_separate_offsets_and_stop_on_release(self):
        data = b"x" * 2**20 + b"tail"
        self.path.write_bytes(data)
        if os.name != "nt":
            self.enterContext(patch("apps.issues.research_files._open_local",
                                    lambda root, name: (root / name).open("rb")))
        with self.check(max_bytes=len(data)) as verified:
            first, second = verified.chunks(), verified.chunks()
            self.assertEqual(next(first), data[:-4])
            self.assertEqual(next(second), data[:-4])
            self.assertEqual(next(first), b"tail")
            self.assertEqual(list(first), [])
        with self.assertRaises(ValueError):
            next(second)

    def test_bounded_stream_rejects_short_long_or_expired_read(self):
        data = b"a" * (2**20 + 3)

        class Reader(io.BytesIO):
            def read(self, size):
                if not 0 < size <= 2**20:
                    raise AssertionError("unbounded read")
                return super().read(size)

        with patch("apps.issues.research_files.time.monotonic", return_value=1) as clock:
            self.assertEqual(_hash_stream(Reader(data), len(data), 2), hashlib.sha256(data).hexdigest())
            for delta in (-1, 1):
                with self.assertRaises(ValueError):
                    _hash_stream(Reader(data), len(data) + delta, 2)
            for ticks in ([1, 2], [1, 1, 2]):
                clock.side_effect = ticks
                with self.assertRaises(ValueError):
                    _hash_stream(Reader(data), len(data), 2)

    @unittest.skipIf(os.name == "nt", "Windows has mandatory sharing checks")
    def test_no_unlocked_fallback(self):
        self.path.write_bytes(b"a")
        with self.assertRaises(OSError), self.check():
            self.fail("unexpected unlocked file")

    @unittest.skipUnless(os.name == "nt", "Windows handle sharing")
    def test_locked_until_release_and_bound_to_exact_name(self):
        self.path.write_bytes(b"original")
        with self.path.open("r+b"), self.assertRaises(OSError), self.check():
            self.fail("another writer has the file")
        with self.check() as verified:
            self.assertEqual(verified.digest_for(7, self.token, "dataset"),
                             hashlib.sha256(b"original").hexdigest())
            for key in ((8, self.token, "dataset"), (7, "c"*48, "dataset"),
                        (7, self.token, "checkpoint")):
                with self.assertRaises(ValueError):
                    verified.digest_for(*key)
            with self.assertRaises(OSError):
                self.path.write_bytes(b"change")
            with self.assertRaises(OSError):
                self.path.rename(self.tmp / "moved")
        self.path.write_bytes(b"change")
        with self.assertRaises(ValueError):
            verified.digest_for(7, self.token, "dataset")

    @unittest.skipUnless(os.name == "nt", "Windows handle sharing")
    def test_no_missing_empty_oversized_or_linked_output(self):
        with self.assertRaises(OSError), self.check():
            self.fail("missing file")
        for data in (b"", b"a"*11):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError), self.check():
                self.fail("invalid size")
        self.path.write_bytes(b"ok")
        os.link(self.path, self.tmp / "alias")
        with self.assertRaises(ValueError), self.check():
            self.fail("hard link")
        with self.assertRaises(ValueError), self.check(root=Path(".")):
            self.fail("relative directory")
