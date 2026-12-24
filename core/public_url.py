"""Canonical public links sent outside the current browser request."""

import os


def public_base_url():
    return (os.getenv("DIETER_PUBLIC_URL") or "https://deeter.ai").rstrip("/")
