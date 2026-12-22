"""Public contracts for read-only conversations.

These types deliberately contain no callbacks for tools, actions, or writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, Sequence


class ResponseState(str, Enum):
    READY = "ready"
    UNAVAILABLE = "unavailable"
    QUOTA_EXHAUSTED = "quota_exhausted"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ConversationError(RuntimeError):
    """A display-safe, fail-closed conversation error."""

    def __init__(self, state: ResponseState, reason: str):
        super().__init__(reason)
        self.state = state
        self.reason = reason


@dataclass(frozen=True)
class Capability:
    provider: str
    actual_model: str
    incremental_cost: str
    evidence: str
    evidence_checked_at: float
    evidence_ttl_seconds: int = 3600
    worker_healthy: bool = True
    allowance_available: bool = True
    allows_tools: bool = False
    allows_actions: bool = False
    allows_writes: bool = False


@dataclass(frozen=True)
class Message:
    role: str
    text: str


@dataclass(frozen=True)
class ProviderRequest:
    request_id: str
    conversation_id: str
    provider: str
    messages: Sequence[Message]


@dataclass(frozen=True)
class ProviderResult:
    request_id: str
    conversation_id: str
    provider: str
    actual_model: str
    text: str
    state: ResponseState = ResponseState.READY
    input_units: int | None = None
    output_units: int | None = None
    latency_ms: int | None = None


class Provider(Protocol):
    def capability(self) -> Capability: ...

    def answer(self, request: ProviderRequest) -> ProviderResult: ...


@dataclass
class Conversation:
    id: str
    owner_id: str
    source_app: str
    source_record: str
    provider: str
    created_at: float
    touched_at: float
    messages: list[Message] = field(default_factory=list)
    in_flight: str | None = None
    retries: int = 0
    cancelled_requests: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ConversationReply:
    conversation_id: str
    requested_provider: str
    actual_provider: str
    actual_model: str
    billing_status: str
    billing_evidence: str
    state: ResponseState
    text: str
    input_units: int | None = None
    output_units: int | None = None
    latency_ms: int | None = None
