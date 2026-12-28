"""Core types for MCP tool definitions.

This module contains the shared types used across MCP tool implementations:
- ToolPermission: Enum for tool permission levels
- ToolParams: Base class for tool parameter models
- ToolResult: Standard result wrapper for tool execution
- Tool: Protocol defining the tool contract
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from ..chat.cards import ActionType as ActionType
from ..chat.cards import DisplayInfo, ToolResult
from ..chat.cards import get_action_type_from_tool_name as get_action_type_from_tool_name

if TYPE_CHECKING:
    from ..homebox.client import HomeboxClient

__all__ = [
    "ToolPermission",
    "ToolParams",
    "ToolResult",
    "Tool",
    "DisplayInfo",
]


class ToolPermission(StrEnum):
    """Permission level required to execute a tool.

    READ: Safe to auto-execute, no side effects
    WRITE: Modifies data, requires user approval
    DESTRUCTIVE: Deletes data, requires approval + confirmation
    """

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ToolParams(BaseModel):
    """Base class for tool parameter models.

    All tool Params inner classes should inherit from this to ensure
    consistent configuration (extra="forbid" catches typos in param names).
    """

    model_config = ConfigDict(
        populate_by_name=True,
        extra="forbid",  # Reject unknown parameters
    )


@runtime_checkable
class Tool[ParamsT: ToolParams](Protocol):
    """Protocol defining the tool contract.

    All tool implementations must satisfy this protocol by providing:
    - name: Unique identifier for the tool
    - description: Human-readable description
    - permission: Required permission level
    - Params: Pydantic model class for parameter validation
    - execute: Async method to perform the tool's action
    """

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def permission(self) -> ToolPermission: ...

    @property
    def Params(self) -> type[ParamsT]:
        """Model used to validate this tool's arguments."""
        ...

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: ParamsT,
    ) -> ToolResult:
        """Execute the tool with validated parameters.

        Args:
            client: HomeboxClient instance for API calls
            token: Authentication token for Homebox
            params: Validated parameters (instance of self.Params)

        Returns:
            ToolResult with success/error status and data
        """
        ...
