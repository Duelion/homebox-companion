"""Approval service for managing pending action execution.

This module provides the ApprovalService which handles the approval
lifecycle: validation, execution, and cleanup. This separates execution
coordination from pure session state management.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import ValidationError

from ..inventory.dispatch import QueryError
from .cards import ToolResult
from .presenters import editable

if TYPE_CHECKING:
    from .session import ChatSession, PendingApproval
    from .tools import ChatTools


class ApprovalService:
    """Handles approval lifecycle: validation, execution, cleanup.

    This service extracts execution coordination from ChatSession,
    keeping session as a pure state container while this class
    handles the execution flow.

    Example:
        >>> service = ApprovalService(session, executor)
        >>> result, approval = await service.execute(approval_id)
        >>> service.reject(approval_id, "user cancelled")
    """

    def __init__(self, session: ChatSession, executor: ChatTools) -> None:
        """Initialize the approval service.

        Args:
            session: ChatSession for state management.
            executor: ChatTools for tool execution.
        """
        self._session = session
        self._executor = executor

    async def execute(
        self,
        approval_id: str,
        modified_params: dict[str, Any] | None = None,
        confirm_delete: bool = False,
    ) -> tuple[ToolResult, PendingApproval]:
        """Execute an approved action and update session history atomically.

        This method encapsulates the full approval execution lifecycle:
        1. Validates the approval exists and is not expired
        2. Merges any user-modified parameters
        3. Claims the approval before execution, so it cannot be retried
        4. Executes the tool via ChatTools and updates history

        Args:
            approval_id: ID of the approval to execute.
            modified_params: Optional parameters to override the original.

        Returns:
            Tuple of (ToolResult, PendingApproval) - the result and the executed approval.

        Raises:
            ValueError: If approval not found or expired.
        """
        # 1. Validate approval exists and is not expired
        approval = self._session.get_pending_approval(approval_id)
        if not approval:
            raise ValueError(f"Approval not found or expired: {approval_id}")
        identity_scope = self._executor.identity_scope
        current_group = self._executor.group_id
        if approval.identity_scope != identity_scope or approval.group_id != current_group:
            raise ValueError("Approval does not belong to the current Homebox identity and group")

        # 2. Merge parameters
        final_params = {**approval.parameters}
        if modified_params:
            final_params.update(modified_params)

        # Validate before claiming, so an invalid edit leaves the approval pending
        # for the user to correct instead of consuming it.
        tool = self._executor.get_tool(approval.tool_name)
        if tool is not None:
            try:
                tool.Params(**final_params)
            except ValidationError as e:
                logger.warning(
                    f"Rejected edited parameters for {approval.tool_name}: {e.error_count()} validation errors"
                )
                details = "; ".join(f"{'.'.join(map(str, x['loc']))} {x['msg']}" for x in e.errors(include_input=False))
                return ToolResult(success=False, error=f"Invalid parameters: {details}"), approval

        if tool is None or not self._executor.requires_approval(approval.tool_name):
            return ToolResult(success=False, error="Action is unavailable."), approval
        if set(modified_params or {}) - editable(approval.tool_name, approval.parameters):
            return ToolResult(success=False, error="This field cannot be edited."), approval
        if self._executor.is_destructive(approval.tool_name) and not confirm_delete:
            return ToolResult(success=False, error="Confirm deletion of this target."), approval

        try:
            self._session.check_create(approval.tool_name, final_params)
        except QueryError as exc:
            return ToolResult(success=False, error=str(exc)), approval

        # No await occurs between validation and claim. Even if execution is
        # cancelled or its outcome is uncertain, this write cannot be retried.
        if self._session.claim_pending_approval(approval_id) is None:
            raise ValueError(f"Approval not found or expired: {approval_id}")

        self._session.outcomes[approval_id] = {
            "approval_state": "consumed",
            "success": False,
            "tool": approval.tool_name,
            "data": {"status": "in_progress"},
            "error": "Execution interrupted or still running. Verify Homebox before retrying.",
        }
        # 3. Execute the tool
        logger.info(f"Executing approved action: {approval.tool_name} ({len(final_params)} parameters)")
        try:
            result = await self._executor.commit(approval, final_params)
        except BaseException:
            outcome = self._session.outcomes[approval_id]
            data = self._executor.recover(approval_id) or {"status": "outcome_unknown"}
            self._session.record_creation(approval, final_params, data)
            outcome.update(
                data=data,
                success=data["status"] == "completed",
                error=data.get("message")
                or "Execution was interrupted and the result is unknown. Check Homebox before retrying.",
            )
            if approval.tool_call_id:
                self._session.update_tool_message(approval.tool_call_id, json.dumps(outcome))
            raise

        self._session.record_creation(approval, final_params, result.data)
        if result.success and isinstance(result.data, dict) and final_params.get("name"):
            result.data.setdefault("name", final_params["name"])
        self._session.outcomes[approval_id].update(success=result.success, data=result.data, error=result.error)
        # Log execution result for debugging
        logger.debug(f"Approved action result: {approval.tool_name} success={result.success}")

        # 4. Update the tool message in history (use tool_call_id directly from approval)
        if approval.tool_call_id:
            edited = sorted(key for key in (modified_params or {}) if final_params[key] != approval.parameters.get(key))
            result_message = {
                "approval_state": "consumed",
                "user_edited_fields": edited,
                **({"warning": result.metadata["warning"]} if result.metadata and "warning" in result.metadata else {}),
                **(
                    {"quantity_change": result.metadata["quantity_change"]}
                    if result.success and result.metadata and "quantity_change" in result.metadata
                    else {}
                ),
                "success": result.success,
                "data": result.data,
                "error": result.error,
                "message": (
                    f"Action '{approval.tool_name}' executed successfully."
                    if result.success
                    else f"Action '{approval.tool_name}' was not confirmed. {result.error}"
                ),
            }
            self._session.update_tool_message(approval.tool_call_id, json.dumps(result_message))

        return result, approval

    def reject(self, approval_id: str, reason: str) -> bool:
        """Reject an approval and update history.

        This is a convenience method that delegates to session.reject_approval.

        Args:
            approval_id: ID of the approval to reject.
            reason: Reason for rejection shown in history.

        Returns:
            True if approval was found and rejected, False otherwise.
        """
        return self._session.reject_approval(approval_id, reason)

    def get_approval(self, approval_id: str) -> PendingApproval | None:
        """Get a pending approval by ID.

        Args:
            approval_id: The approval ID to look up.

        Returns:
            The PendingApproval or None if not found/expired.
        """
        return self._session.get_pending_approval(approval_id)
