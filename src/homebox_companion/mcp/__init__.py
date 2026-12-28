"""Deprecated direct Python tool classes. Companion uses inventory and tooling.

The legacy HTTP API, credential placeholder and ToolExecutor have been removed.
Existing Python callers may still import the old tool classes during migration.
"""

from .tools import get_tools, register_tool
from .types import DisplayInfo, ToolPermission, ToolResult

__all__ = [
    "get_tools",
    "register_tool",
    "ToolPermission",
    "ToolResult",
    "DisplayInfo",
]
