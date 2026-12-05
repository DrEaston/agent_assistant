"""Encryption for restricted memory notes (Studio #54).

The key is DIETER_MEMORY_KEY, a Fernet key kept in Google Secret Manager (docs/cloud_run_deployment.md). Without it,
restricted notes can't be saved or read; the database and its Cloud Storage backups only ever hold the ciphertext.
A preview copy of the site doesn't get the key, so restricted notes stay locked there.

fingerprint() is a keyed hash of a note's words: what a deleted note leaves behind (a tombstone), so the same thing
isn't learned or imported again without keeping its text.
"""

import hashlib
import hmac
import os

ENV = "DIETER_MEMORY_KEY"


def _key():
    return (os.getenv(ENV) or "").strip()


def available():
    return bool(_key())


def _fernet():
    from cryptography.fernet import Fernet

    return Fernet(_key().encode())


def encrypt(text):
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(token):
    """The note's text, or None when the key is missing or wrong (the note stays locked)."""
    if not token or not available():
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:  # wrong key or damaged: never show it, never crash a chat
        return None


def fingerprint(normalized):
    """Keyed when the key is set (a plain hash of a short note could be guessed); unkeyed otherwise."""
    secret = _key().encode() or b"dieter-memory"
    return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def fingerprints(normalized):
    """Every fingerprint the same words may have been saved under (before and after the key was set)."""
    return {fingerprint(normalized),
            hmac.new(b"dieter-memory", normalized.encode("utf-8"), hashlib.sha256).hexdigest()}


def new_key():
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("ascii")
