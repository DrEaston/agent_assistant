"""Getting an image's bytes from a link ChatGPT hands over (its `download_url` for a file parameter).

Only https to a public address, so a crafted link can't reach Dieter's own network; a size cap and a timeout. The
link is short-lived and signed: it's used once here and never stored or logged.
"""

from core import safe_fetch

MAX_BYTES = 25 * 1024 * 1024
TIMEOUT = 20


def public_https(url):
    """(ok, why)."""
    try:
        safe_fetch.inspect_url(url)
        return True, ""
    except safe_fetch.FetchError as exc:
        return False, str(exc)


def download(url, max_bytes=MAX_BYTES):
    """(bytes, problem)."""
    try:
        return safe_fetch.fetch(url, max_bytes=max_bytes, timeout=TIMEOUT), None
    except safe_fetch.FetchError as exc:
        return None, str(exc).replace("the download is over", "the image is over")
