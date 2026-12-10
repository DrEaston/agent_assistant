"""Small shared contract for production health probes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    summary: str
