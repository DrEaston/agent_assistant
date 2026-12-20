"""Fail-closed adapters used by the synthetic Studio profile."""

from dataclasses import dataclass, field


class ExternalActionDisabled(RuntimeError):
    pass


@dataclass
class RecordingAdapters:
    """Records attempted side effects without performing network or host actions."""

    events: list[tuple[str, str]] = field(default_factory=list)

    def _disabled(self, capability: str, detail: str = "") -> None:
        self.events.append((capability, detail))
        raise ExternalActionDisabled(f"{capability} is disabled in local demo mode")

    def repository(self, detail: str = "") -> None:
        self._disabled("repository", detail)

    def provider(self, detail: str = "") -> None:
        self._disabled("provider", detail)

    def notify(self, detail: str = "") -> None:
        self._disabled("notification", detail)

    def merge(self, detail: str = "") -> None:
        self._disabled("merge", detail)

    def deploy(self, detail: str = "") -> None:
        self._disabled("deploy", detail)

    def spend(self, detail: str = "") -> None:
        self._disabled("spend", detail)
