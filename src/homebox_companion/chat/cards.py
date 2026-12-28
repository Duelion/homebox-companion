"""Chat presentation models."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ActionType = Literal["create", "update", "delete"]


def get_action_type_from_tool_name(tool_name: str) -> ActionType:
    """Derive action type from tool name convention.

    Tool names follow the pattern: {action}_{target} (e.g., create_item, delete_tag).
    This function extracts the action prefix to determine the UI action type.

    Args:
        tool_name: The tool name (e.g., "create_item", "update_location")

    Returns:
        The action type: 'create', 'update', or 'delete'
    """
    if tool_name.startswith("create_"):
        return "create"
    if tool_name.startswith("delete_"):
        return "delete"
    # Default to 'update' for update_*, upload_*, ensure_*, etc.
    return "update"


class DisplayInfo(BaseModel):
    """Human-readable display info for approval actions.

    Used by the approval UI to show user-friendly details about
    the action being approved (e.g., item name, location, action type).
    """

    model_config = ConfigDict(extra="allow")  # Allow additional fields

    action_type: ActionType | None = None  # Derived from tool name: create, update, delete
    target_name: str | None = None  # Name of the target being operated on (item, location, tag)
    item_name: str | None = None  # Kept for backward compatibility with item operations
    asset_id: str | None = None
    location: str | None = None
    current_quantity: int | float | None = None
    destructive: bool = False
    summary: str | None = None
    generic: bool = False
    editable_fields: list[str] = []


class ToolResult(BaseModel):
    """Standard result wrapper for tool execution.

    Attributes:
        success: Whether the operation succeeded
        data: The result data (on success) or None
        error: Error message (on failure) or None
        metadata: Optional additional metadata (auto-computed if not provided)
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    success: bool
    data: Any = None
    error: str | None = None
    metadata: dict[str, Any] | None = None

    def _compute_metadata(self) -> dict[str, Any]:
        """Compute metadata based on the data type.

        Returns:
            Dictionary with computed metadata fields.
        """
        meta: dict[str, Any] = {}

        if self.data is None:
            return meta

        if isinstance(self.data, list):
            meta["count"] = len(self.data)
            meta["type"] = "list"
        elif isinstance(self.data, dict):
            meta["type"] = "object"
            # Include name if present (common in single item results)
            if "name" in self.data:
                meta["name"] = self.data["name"]
            # Include count for nested lists (e.g., {"items_updated": 5})
            for key in ("items_updated", "count"):
                if key in self.data:
                    meta["count"] = self.data[key]
                    break

        return meta

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for MCP response.

        Automatically includes metadata about the result (count, type, etc.)
        to help the AI understand the scope of the response.
        """
        if self.success:
            # Merge explicit metadata with computed metadata
            computed = self._compute_metadata()
            final_meta = {**computed, **(self.metadata or {})}

            result: dict[str, Any] = {"success": True}
            if final_meta:
                result["metadata"] = final_meta
            result["data"] = self.data
            return result
        return {"success": False, "error": self.error}
