import unittest
from unittest.mock import patch

from core import safe_fetch


PUBLIC = {"example.com": {"93.184.216.34"}}


def resolve(host, port):
    value = PUBLIC.get(host)
    if isinstance(value, Exception):
        raise value
    return value or {host}


class Response:
    def __init__(self, status=200, body=b"ok", headers=None):
        self.status, self.body = status, body
        self.headers = headers or {}

    def getheader(self, name):
        return self.headers.get(name)

    def read(self, amount):
        result, self.body = self.body[:amount], self.body[amount:]
        return result


class Connection:
    def __init__(self, response):
        self.response = response
        self.request_args = None

    def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)

    def getresponse(self):
        return self.response

    def close(self):
        pass


class SafeFetchTests(unittest.TestCase):
    def test_rejects_unsafe_url_forms_and_addresses(self):
        bad = [
            "ftp://example.com/x", "https://user:pass@example.com/x", "https://metadata.google.internal/x",
            "https://127.0.0.1/x", "https://10.0.0.1/x", "https://169.254.169.254/x", "https://[::1]/x",
            "https://2130706433/x", "https://0x7f000001/x",
        ]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(safe_fetch.FetchError):
                safe_fetch.inspect_url(url, resolver=resolve)

    def test_rejects_mixed_dns_and_lookup_failure(self):
        with self.assertRaises(safe_fetch.FetchError):
            safe_fetch.inspect_url("https://example.com", resolver=lambda *_: {"93.184.216.34", "10.0.0.1"})
        with self.assertRaises(safe_fetch.FetchError):
            safe_fetch.inspect_url("https://example.com", resolver=lambda *_: (_ for _ in ()).throw(OSError()))

    def test_pins_connection_to_validated_address_and_keeps_host(self):
        made = []

        def factory(target, address, timeout):
            made.append((target, address))
            return Connection(Response(headers={"Content-Type": "image/png"}))

        self.assertEqual(safe_fetch.fetch("https://example.com/a", resolver=resolve,
                                         connection_factory=factory), b"ok")
        self.assertEqual(made[0][1], "93.184.216.34")

    def test_revalidates_redirect_and_blocks_private_destination(self):
        connection = Connection(Response(302, headers={"Location": "http://127.0.0.1/secret"}))
        with self.assertRaises(safe_fetch.FetchError):
            safe_fetch.fetch("https://example.com", schemes=("http", "https"), resolver=resolve,
                             connection_factory=lambda *_: connection)

    def test_redirect_loop_size_type_status_and_timeout_fail_closed(self):
        cases = [
            (Response(302, headers={"Location": "/again"}), {}, "redirected"),
            (Response(body=b"12345"), {"max_bytes": 4}, "over"),
            (Response(headers={"Content-Type": "text/html"}), {"content_types": {"image/png"}}, "file type"),
            (Response(headers={"Content-Length": "lots"}), {}, "invalid size"),
            (Response(500), {}, "500"),
        ]
        for response, kwargs, text in cases:
            with self.subTest(text=text), self.assertRaisesRegex(safe_fetch.FetchError, text):
                safe_fetch.fetch("https://example.com", resolver=resolve, max_redirects=0,
                                 connection_factory=lambda *_: Connection(response), **kwargs)
        with patch("core.safe_fetch.time.monotonic", side_effect=[0, 2]):
            with self.assertRaisesRegex(safe_fetch.FetchError, "timed out"):
                safe_fetch.fetch("https://example.com", resolver=resolve, timeout=1,
                                 connection_factory=lambda *_: Connection(Response()))


if __name__ == "__main__":
    unittest.main()
