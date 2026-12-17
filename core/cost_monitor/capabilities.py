"""Read-only capability gate for Google Cloud billing telemetry."""

from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import os
from typing import Mapping, Protocol


class CapabilityStatus(str, Enum):
    NOT_CONFIGURED = "not_configured"
    PERMISSION_DENIED = "permission_denied"
    SOURCE_ERROR = "source_error"
    AVAILABLE = "available"


class MetadataProbe(Protocol):
    """A metadata-only check for an existing source; it must not query costs."""

    def __call__(self, resource: str) -> None: ...


@dataclass(frozen=True)
class SourceCapability:
    source: str
    status: CapabilityStatus
    resource_alias: str | None
    blocker: str | None


@dataclass(frozen=True)
class BillingCapabilities:
    status: CapabilityStatus
    export: SourceCapability
    budget: SourceCapability
    safe_to_collect: bool
    changes_made: bool = False

    def safe_dict(self) -> dict:
        """JSON-safe diagnostic containing aliases, never full cloud identifiers."""
        return asdict(self)


EXPORT_ENV = "DIETER_BILLING_EXPORT_TABLE"
BUDGET_ENV = "DIETER_BILLING_BUDGET_RESOURCE"


def _alias(resource: str) -> str:
    digest = hashlib.sha256(resource.encode("utf-8")).hexdigest()[:8]
    return f"configured-{digest}"


def _source(name: str, env_name: str, resource: str | None, probe: MetadataProbe | None) -> SourceCapability:
    if not resource:
        return SourceCapability(name, CapabilityStatus.NOT_CONFIGURED, None,
                                f"Set {env_name} to the existing read-only resource.")
    alias = _alias(resource)
    if probe is None:
        return SourceCapability(name, CapabilityStatus.NOT_CONFIGURED, alias,
                                f"{name} is named, but its read-only metadata probe is not installed.")
    try:
        probe(resource)
    except PermissionError:
        return SourceCapability(name, CapabilityStatus.PERMISSION_DENIED, alias,
                                f"The runtime identity cannot read {name} metadata.")
    except Exception as exc:
        return SourceCapability(name, CapabilityStatus.SOURCE_ERROR, alias,
                                f"The {name} metadata check failed ({type(exc).__name__}).")
    return SourceCapability(name, CapabilityStatus.AVAILABLE, alias, None)


def capability_report(
    environ: Mapping[str, str] | None = None,
    export_probe: MetadataProbe | None = None,
    budget_probe: MetadataProbe | None = None,
) -> BillingCapabilities:
    """Check configuration and metadata access without reading billing figures."""
    environ = os.environ if environ is None else environ
    export = _source("billing export", EXPORT_ENV, environ.get(EXPORT_ENV), export_probe)
    budget = _source("billing budget", BUDGET_ENV, environ.get(BUDGET_ENV), budget_probe)
    statuses = {export.status, budget.status}
    if statuses == {CapabilityStatus.AVAILABLE}:
        status = CapabilityStatus.AVAILABLE
    elif CapabilityStatus.PERMISSION_DENIED in statuses:
        status = CapabilityStatus.PERMISSION_DENIED
    elif CapabilityStatus.SOURCE_ERROR in statuses:
        status = CapabilityStatus.SOURCE_ERROR
    else:
        status = CapabilityStatus.NOT_CONFIGURED
    return BillingCapabilities(status, export, budget, status == CapabilityStatus.AVAILABLE)
