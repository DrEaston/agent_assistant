"""Deterministic, credential-free provider used by isolated Studio tests."""

from dataclasses import dataclass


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
