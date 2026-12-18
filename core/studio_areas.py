"""Canonical Studio area names shared by intake, storage, and build scheduling."""


BUILD_SYSTEM_AREA = "Build system"
_BUILD_SYSTEM_LONG_PREFIX = "build system (studio, builds, lanes, workers, usage, deploys"


def canonical_area(area, default=""):
    """Collapse historical long/truncated build-system labels to the lock identity."""
    cleaned = " ".join(str(area or "").split())
    folded = cleaned.casefold()
    if folded == BUILD_SYSTEM_AREA.casefold() or folded.startswith(_BUILD_SYSTEM_LONG_PREFIX):
        return BUILD_SYSTEM_AREA
    return cleaned or default


def area_lock_key(area):
    """Return the case-insensitive identity used by the build scheduler."""
    return canonical_area(area).casefold()
