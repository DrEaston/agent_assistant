"""Local Studio outputs. Only the trusted companion supplies the directory and budget."""

import hashlib
import os
import re
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from pathlib import Path


def _filename(build, attempt, kind):
    if (type(build) is not int or not 0 < build < 2**63
            or type(attempt) is not str or not re.fullmatch("[0-9a-f]{48}", attempt)
            or type(kind) is not str or kind not in ("dataset", "checkpoint", "metrics")):
        raise ValueError("Invalid research output")
    # Keep the launch token out of filenames, including any path in an OS error.
    reference = hashlib.sha256(attempt.encode("ascii")).hexdigest()
    return f"{build}-{reference}-{kind}"


def _hash_stream(stream, size, deadline):
    """Read exactly the measured length in bounded chunks, outside the journal lock."""
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        if time.monotonic() >= deadline:
            raise ValueError("Research output verification timed out")
        block = stream.read(min(remaining, 1024 * 1024))
        if not block:
            raise ValueError("Short research output")
        digest.update(block)
        remaining -= len(block)
    if stream.read(1) or time.monotonic() >= deadline:
        raise ValueError("Research output verification incomplete")
    return digest.hexdigest()


def local_root(root):
    """Validate the fixed local directory before any lookup inside it."""
    if os.name != "nt":
        raise OSError("Research file locking requires Windows")
    import ctypes

    root = Path(root)
    if (not root.is_absolute() or not re.fullmatch("[a-zA-Z]:", root.drive)
            or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3  # DRIVE_FIXED
            or root.resolve(strict=True) != root or not root.is_dir()):
        raise ValueError("Expected a fixed local research directory")
    return root


def _open_local(root, name):
    """Deny concurrent writes and deletion for the lifetime of this Windows handle."""
    root = local_root(root)
    import _winapi
    import ctypes
    import msvcrt

    path = root / name
    # Never follow a link at the leaf, including one swapped in after a path check.
    share_read, open_reparse_point = 1, 0x00200000
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share_read, 0,
                                _winapi.OPEN_EXISTING, open_reparse_point, 0)
    try:
        actual = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetFinalPathNameByHandleW(
            ctypes.c_void_p(handle), actual, len(actual), 0)
        attributes = (ctypes.c_ulong * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        if (not 0 < length < len(actual) or actual.value != "\\\\?\\" + str(path)
                or not ctypes.windll.kernel32.GetFileInformationByHandleEx(
                    ctypes.c_void_p(handle), 9, attributes, ctypes.sizeof(attributes))
                or attributes[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or _winapi.GetFileType(handle) != _winapi.FILE_TYPE_DISK):
            raise ValueError("Unexpected research output location")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb", buffering=0)


def _identity(stream):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
        raise ValueError("Expected a single regular research output")
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


@dataclass(frozen=True, repr=False)
class LockedOutput:
    """Local only. Never deserialize a digest or handle from an event."""
    _name: str
    _stream: object
    _identity: tuple
    _digest: str

    _read_lock: Lock = field(default_factory=Lock, init=False, compare=False)

    def check_open(self):
        if self._stream.closed or _identity(self._stream) != self._identity:
            raise ValueError("Research output no longer available")

    def chunks(self):
        """Read-only simulated consumer. Never reopen a path or expose a descriptor."""
        offset = 0
        size = self._identity[-1]
        while offset < size:
            with self._read_lock:
                self.check_open()
                self._stream.seek(offset)
                block = self._stream.read(min(size - offset, 1024 * 1024))
                if not block:
                    raise ValueError("Short research input")
                self.check_open()
            offset += len(block)
            yield block

    def digest_for(self, build, attempt, kind):
        self.check_open()
        if self._name != _filename(build, attempt, kind):
            raise ValueError("Unverified research output")
        return self._digest


@contextmanager
def verify_output(root, build, attempt, kind, *, max_bytes, timeout_seconds):
    """Hold the verified file open across journal checks and simulated handoff."""
    if (type(max_bytes) is not int or not 0 < max_bytes < 2**63
            or type(timeout_seconds) is not int or not 0 < timeout_seconds < 2**31):
        raise ValueError("Missing research verification budget")
    name = _filename(build, attempt, kind)
    deadline = time.monotonic() + timeout_seconds
    with _open_local(root, name) as stream:
        identity = _identity(stream)
        size = identity[-1]
        if not 0 < size <= max_bytes:
            raise ValueError("Research output outside approved size")
        digest = _hash_stream(stream, size, deadline)
        output = LockedOutput(name, stream, identity, digest)
        output.digest_for(build, attempt, kind)
        yield output
