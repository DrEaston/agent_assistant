"""Deterministic, credential-free provider used by isolated Studio tests."""

from dataclasses import dataclass
from typing import Callable, Protocol

from .policy import WorkspacePolicyBlocked


@dataclass(frozen=True)
class ProviderResult:
    text: str
    input_units: int
    output_units: int
    cost_cents: int


class FakeProvider:
    """Return predictable output and accounting without network or secrets."""

    name = "deterministic-fake"

    def complete(self, prompt: str) -> ProviderResult:
        normalized = " ".join(prompt.split())
        input_units = len(normalized.split())
        text = f"Synthetic response for {input_units} input units"
        return ProviderResult(text=text, input_units=input_units, output_units=6, cost_cents=input_units + 6)


class Provider(Protocol):
    name: str

    def complete(self, prompt: str) -> ProviderResult: ...


class WorkspaceProvider:
    """Enforce the saved workspace stop at the provider invocation boundary."""

    def __init__(self, provider: Provider, emergency_stopped: Callable[[], bool]):
        self.provider = provider
        self.emergency_stopped = emergency_stopped
        self.name = provider.name

    def complete(self, prompt: str) -> ProviderResult:
        if self.emergency_stopped():
            raise WorkspacePolicyBlocked("Emergency stop is enabled")
        return self.provider.complete(prompt)


def compose_workspace_provider(provider: Provider, emergency_stopped: Callable[[], bool]) -> Provider:
    """Return the only provider shape exposed by the Studio composition root."""
    return WorkspaceProvider(provider, emergency_stopped)
