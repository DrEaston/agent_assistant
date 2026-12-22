"""Provider-neutral, read-only conversation infrastructure."""

from .service import ConversationService
from .allowance import AllowanceDenied, AllowanceReservation, IncludedAllowance
from .companion import CompanionBroker, CompanionError
from .included_provider import IncludedProvider
from .store import ThreadNotFound, ThreadStore
from .types import Capability, ConversationError, ProviderResult, ResponseState

__all__ = [
    "Capability",
    "AllowanceDenied",
    "AllowanceReservation",
    "CompanionBroker",
    "CompanionError",
    "ConversationError",
    "ConversationService",
    "IncludedAllowance",
    "IncludedProvider",
    "ProviderResult",
    "ResponseState",
    "ThreadNotFound",
    "ThreadStore",
]
