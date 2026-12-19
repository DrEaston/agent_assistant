"""A single, pinned network boundary for fetching user-supplied URLs."""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit


METADATA_HOSTS = {"metadata", "metadata.google.internal"}


class FetchError(ValueError):
    """A safe explanation for a refused or failed fetch."""


@dataclass(frozen=True)
class Target:
    url: str
    scheme: str
    host: str
    port: int
    path: str
    addresses: tuple[str, ...]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _resolve(host, port):
    return {item[4][0].split("%")[0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}


def inspect_url(url, *, schemes=("https",), resolver=_resolve):
    """Parse and resolve a URL, rejecting anything that is not wholly public."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except (TypeError, ValueError) as exc:
        raise FetchError("the link is invalid") from exc
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".").lower()
    if scheme not in schemes or not host:
        raise FetchError(f"the link must use {' or '.join(schemes)}")
    if parts.username is not None or parts.password is not None:
        raise FetchError("the link must not contain credentials")
    if host in METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise FetchError("the link points at a private address")
    port = port or (443 if scheme == "https" else 80)
    try:
        addresses = tuple(sorted(resolver(host, port)))
    except (OSError, UnicodeError) as exc:
        raise FetchError(f"couldn't look up the host ({exc.__class__.__name__})") from exc
    if not addresses:
        raise FetchError("the host has no address")
    try:
        if any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise FetchError("the link points at a private address")
    except ValueError as exc:
        raise FetchError("the host returned an invalid address") from exc
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return Target(url, scheme, host, port, path, addresses)


def _connection(target, address, timeout):
    if target.scheme == "https":
        return _PinnedHTTPSConnection(target.host, target.port, address, timeout)
    return http.client.HTTPConnection(address, target.port, timeout=timeout)


def fetch(url, *, schemes=("https",), max_bytes=25 * 1024 * 1024, content_types=None,
          timeout=20, max_redirects=3, resolver=_resolve, connection_factory=_connection):
    """Return response bytes while pinning each request to its validated DNS result."""
    deadline = time.monotonic() + timeout
    current = url
    for hop in range(max_redirects + 1):
        target = inspect_url(current, schemes=schemes, resolver=resolver)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("the download timed out")
        connection = connection_factory(target, target.addresses[0], remaining)
        try:
            connection.request("GET", target.path, headers={"Host": target.host, "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                if hop == max_redirects:
                    raise FetchError("the download redirected too many times")
                current = urljoin(current, response.getheader("Location"))
                continue
            if response.status != 200:
                raise FetchError(f"the download answered {response.status}")
            content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].lower()
            if content_types and content_type not in content_types:
                raise FetchError("the download has an unexpected file type")
            declared = response.getheader("Content-Length")
            try:
                too_large = declared and int(declared) > max_bytes
            except ValueError as exc:
                raise FetchError("the download has an invalid size") from exc
            if too_large:
                raise FetchError(f"the download is over {max_bytes // (1024 * 1024)} MB")
            data = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise FetchError("the download timed out")
                chunk = response.read(min(64 * 1024, max_bytes + 1 - len(data)))
                if not chunk:
                    return bytes(data)
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise FetchError(f"the download is over {max_bytes // (1024 * 1024)} MB")
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise FetchError(f"the download failed ({exc.__class__.__name__})") from exc
        finally:
            connection.close()
    raise FetchError("the download redirected too many times")
