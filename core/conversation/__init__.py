"""Provider-neutral, read-only conversation infrastructure."""

from .service import ConversationService
from .types import Capability, ConversationError, ProviderResult, ResponseState

__all__ = [
    "Capability",
    "ConversationError",
    "ConversationService",
    "ProviderResult",
    "ResponseState",
]
