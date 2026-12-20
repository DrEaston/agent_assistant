"""Workspace identity and fail-closed policy for standalone Studio."""

from dataclasses import dataclass
from typing import Literal

Role = Literal["owner", "reviewer", "runner"]

class WorkspaceAccessDenied(PermissionError):
    pass

class WorkspacePolicyBlocked(RuntimeError):
    pass

@dataclass(frozen=True)
class WorkspaceContext:
    actor_id: str
    workspace_id: int
