"""Provider-neutral, read-only conversation infrastructure."""

from .service import ConversationService
from .companion import CompanionBroker, CompanionError
from .store import ThreadNotFound, ThreadStore
from .types import Capability, ConversationError, ProviderResult, ResponseState

__all__ = [
    "Capability",
    "CompanionBroker",
    "CompanionError",
    "ConversationError",
    "ConversationService",
    "ProviderResult",
    "ResponseState",
    "ThreadNotFound",
    "ThreadStore",
]
