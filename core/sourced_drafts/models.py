"""Small shared contract for prose that must remain traceable to Dieter."""

from dataclasses import dataclass
from urllib.parse import urlparse


ALLOWED_SOURCE_KINDS = {"coros", "zepp", "logbook", "project", "studio", "fixture"}
RESTRICTED_SOURCE_KINDS = {"strava", "location", "health", "repository", "chat"}


class DraftValidationError(ValueError):
    pass


@dataclass(frozen=True)
class Claim:
    text: str
    source_kind: str
    source_url: str
    source_label: str


def validate_claims(claims):
    """Require each factual claim to cite an allowlisted page inside Dieter."""
    claims = list(claims or ())
    if not claims:
        raise DraftValidationError("A draft needs at least one sourced claim.")
    for claim in claims:
        if claim.source_kind in RESTRICTED_SOURCE_KINDS or claim.source_kind not in ALLOWED_SOURCE_KINDS:
            raise DraftValidationError(f"{claim.source_kind or 'Unknown'} sources are not allowed.")
        parsed = urlparse(claim.source_url)
        if parsed.scheme or parsed.netloc or not claim.source_url.startswith("/"):
            raise DraftValidationError("Source links must point to a page inside Dieter.")
        if not claim.text.strip() or not claim.source_label.strip():
            raise DraftValidationError("Every claim needs text and a source label.")
    return claims
