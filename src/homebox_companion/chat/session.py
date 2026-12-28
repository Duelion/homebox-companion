"""Chat session and message management.

This module provides session state management for the conversational assistant,
including message history and pending approval tracking.

The ChatSession is the single source of truth for conversation state:
- Message history (with structure-aware truncation)
- Pending approval lifecycle (create, reject)
- Tool message updates

For session storage, see the store module which provides the
SessionStoreProtocol and MemorySessionStore implementation.

Uses Pydantic models for consistency with the Pydantic-first architecture.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, computed_field

from ..core.config import settings
from .cards import DisplayInfo
from .types import ChatMessage

ApprovalOutcomeType = Literal["approved", "rejected", "auto_rejected"]


class ApprovalOutcome(BaseModel):
    """Records the outcome of an approval action.

    Used to communicate approval results to the AI in subsequent messages.

    Attributes:
        tool_name: Name of the tool that was approved/rejected
        outcome: The result - 'approved', 'rejected', or 'auto_rejected'
        success: For approved actions, whether execution succeeded
        item_name: Optional display name for the item affected
    """

    tool_name: str
    outcome: ApprovalOutcomeType
    success: bool | None = None  # Only for approved actions
    item_name: str | None = None


def _compute_default_expiry() -> datetime:
    """Compute default expiry based on settings."""
    timeout_seconds = settings.chat_approval_timeout
    return datetime.now(UTC) + timedelta(seconds=timeout_seconds)


class PendingApproval(BaseModel):
    """A pending action awaiting user approval.

    Attributes:
        id: Unique identifier for this approval request
        tool_name: Name of the tool to execute
        parameters: Tool parameters
        tool_call_id: The tool_call_id from the assistant message (for history updates)
        display_info: Human-readable details for display (e.g., item name, location)
        created_at: When the approval was created
        expires_at: When the approval expires
    """

    id: str
    tool_name: str
    parameters: dict[str, Any]
    tool_call_id: str | None = None  # Links to the tool message in history
    display_info: DisplayInfo = Field(default_factory=DisplayInfo)
    write_key: uuid.UUID = Field(default_factory=uuid.uuid4, exclude=True)
    baseline: str | None = Field(default=None, exclude=True)
    identity_scope: str | None = Field(default=None, exclude=True)
    group_id: str | None = Field(default=None, exclude=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = Field(default_factory=_compute_default_expiry)

    @computed_field
    @property
    def is_expired(self) -> bool:
        """Check if this approval has expired."""
        return datetime.now(UTC) > self.expires_at

    def public_parameters(self) -> dict[str, Any]:
        if self.display_info.generic:
            # Unknown operations opt into a private custom view to reveal anything more.
            return {
                k: (
                    str(v)[:120]
                    if k in {"name", "item_id", "location_id", "tag_id", "quantity"}
                    and isinstance(v, (int, str, float))
                    else "[hidden]"
                )
                for k, v in list(self.parameters.items())[:20]
            }
        return self.parameters

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for API responses.

        Uses Pydantic's model_dump with custom serialization for datetime fields.
        """
        data = self.model_dump(
            include={"id", "tool_name", "parameters", "display_info", "created_at", "expires_at", "is_expired"},
            exclude_none=True,
        )
        # Serialize datetimes to ISO format and exclude None values from display_info
        data["parameters"] = self.public_parameters()
        data["created_at"] = self.created_at.isoformat()
        data["expires_at"] = self.expires_at.isoformat()
        data["display_info"] = self.display_info.model_dump(exclude_none=True)
        return data


# Number of messages from the end of history before tool results are compressed
_TOOL_COMPRESSION_THRESHOLD = 6


class ChatSession:
    """Manages conversation state for a user session.

    This class tracks message history and pending approvals for a single
    conversation session. The server resolves its storage scope from the
    deployment, auth mode, verified user, collection, and browser chat context.

    Attributes:
        session_id: Unique identifier for this session instance (for frontend sync)
        messages: List of messages in the conversation
        pending_approvals: Dict mapping approval ID to PendingApproval
    """

    def __init__(self):
        """Initialize an empty session."""
        # Unique session ID for frontend synchronization
        # Used to detect when backend session was reset (server restart, TTL expiry)
        self.session_id: str = uuid.uuid4().hex[:12]
        self.observations: dict[str, dict[str, Any]] = {}
        self.unresolved_creates: dict[str, str] = {}
        self.receipt_refs: dict[str, tuple[str, str]] = {}
        self.outcomes: dict[str, dict[str, Any]] = {}
        self.messages: list[ChatMessage] = []
        self.pending_approvals: dict[str, PendingApproval] = {}
        # Index for O(1) lookup of tool messages by tool_call_id
        self._tool_message_index: dict[str, ChatMessage] = {}
        # Track recent auto-rejections for context injection
        self._recent_auto_rejections: list[ApprovalOutcome] = []
        # API operations claim the session before their first await. A stream keeps
        # its claim until the response generator closes.
        self._active_operation: str | None = None

    def begin_operation(self, operation: str) -> bool:
        """Claim this session for one state-changing API operation."""
        if self._active_operation is not None:
            return False
        self._active_operation = operation
        return True

    def end_operation(self, operation: str) -> None:
        """Release an operation claim, including after stream cancellation."""
        if self._active_operation == operation:
            self._active_operation = None

    def add_message(self, message: ChatMessage) -> None:
        """Add a message to the conversation history.

        Args:
            message: The message to add
        """
        self.messages.append(message)

        # Maintain tool message index for O(1) lookup
        if message.role == "tool" and message.tool_call_id:
            self._tool_message_index[message.tool_call_id] = message

        logger.trace(f"Added {message.role} message, total: {len(self.messages)}")

    @staticmethod
    def create_identity(name: str, args: dict[str, Any]) -> str:
        from ..inventory.receipts import fingerprint

        return fingerprint(
            [name, str(args.get("name", "")).strip().casefold(), args.get("location_id"), args.get("parent_id")]
        )

    def check_create(self, name: str, args: dict[str, Any]) -> None:
        from ..inventory.dispatch import QueryError

        if name.startswith("create_"):
            previous = self.unresolved_creates.get(self.create_identity(name, args))
            if previous:
                raise QueryError(
                    f"An earlier creation is unresolved ({previous}). Check Homebox. "
                    "Finish the existing record or start a new chat if a separate creation is needed."
                )

    def record_creation(self, approval: PendingApproval, args: dict[str, Any], data: Any) -> None:
        if (
            approval.tool_name.startswith("create_")
            and isinstance(data, dict)
            and data.get("status") in {"created_incomplete", "outcome_unknown", "partial", "in_progress"}
        ):
            for proposal in (approval.parameters, args):
                self.unresolved_creates[self.create_identity(approval.tool_name, proposal)] = (
                    data.get("id") or "ID unknown"
                )

    def outcome_context(self) -> str:
        # Keep server-confirmed outcomes available past the truncated prompt window.
        statuses = [
            {
                "tool": r["tool"],
                "data": {
                    k: v
                    for k, v in r["data"].items()
                    if k
                    in {
                        "status",
                        "id",
                        "attachment_id",
                        "quantity_change",
                        "purchase_price",
                        "changed_fields",
                        "tag_ids",
                    }
                },
            }
            for r in self.outcomes.values()
            if isinstance(r.get("data"), dict)
        ]
        if not statuses:
            return ""
        return "\nRecent write receipts (data only). Never repeat an uncertain or partial creation. " + json.dumps(
            statuses[-20:]
        )

    def scrub_tool_history(self) -> None:
        secrets: set[str] = set()

        def clean(value: Any) -> Any:
            if isinstance(value, list):
                return [clean(v) for v in value]
            if isinstance(value, dict):
                private = {"notes", "serialNumber", "serial_number", "file"}
                secrets.update(v for k, v in value.items() if k in private and isinstance(v, str) and v)
                return {k: clean(v) for k, v in value.items() if k not in private}
            return value

        for message in self.messages:
            for call in message.tool_calls or []:
                cleaned = clean(call.arguments)
                call.arguments.clear()
                call.arguments.update(cleaned)
            if message.role == "tool" and message.content:
                try:
                    row = json.loads(message.content)
                    filtered = clean(row)
                    if row != filtered:
                        message.content = json.dumps(filtered)
                except ValueError:
                    continue

        if not secrets:
            return
        ordered = sorted(secrets, key=len, reverse=True)

        def redact(value: Any) -> Any:
            if isinstance(value, str):
                for secret in ordered:
                    value = value.replace(secret, "[redacted]")
            elif isinstance(value, list):
                return [redact(v) for v in value]
            elif isinstance(value, dict):
                return {k: redact(v) for k, v in value.items()}
            return value

        # A later tool call may echo a serial into a search query or its filters.
        for message in self.messages:
            for call in message.tool_calls or []:
                call.arguments.update(redact(call.arguments))
            if message.content:
                if message.role == "tool":
                    try:
                        message.content = json.dumps(redact(json.loads(message.content)))
                        continue
                    except ValueError:
                        pass
                message.content = redact(message.content)

    def get_history(self, max_messages: int | None = None) -> list[dict[str, Any]]:
        """Get conversation history in LLM format with structure-aware truncation.

        Ensures that 'tool' messages are always preceded by their 'assistant' calls,
        preventing API errors from orphaned tool results during truncation.

        Args:
            max_messages: Maximum number of messages to return.
                         If None, uses settings.chat_max_history.

        Returns:
            List of message dicts in LLM API format
        """
        limit = max_messages or settings.chat_max_history
        if not limit or len(self.messages) <= limit:
            recent_messages = self.messages
        else:
            # Initial slice point
            start_idx = len(self.messages) - limit

            # If we start with a 'tool' message, we MUST move back to find its
            # parent assistant call. The parent must be an assistant message
            # WITH tool_calls that contains this tool's tool_call_id.
            while start_idx > 0:
                msg = self.messages[start_idx]
                if msg.role != "tool":
                    # Found a non-tool message. Verify it's a valid starting point.
                    # If it's an assistant WITH tool_calls, check if the next message
                    # is a tool result for this call - if so, we're good.
                    # If it's user or plain assistant, we're also good.
                    break
                start_idx -= 1

            # Final safety: if start_idx lands on a user message but the next
            # message is a tool result (which would be orphaned), keep moving back.
            # This handles edge cases where tool results follow user messages due
            # to session corruption or manual edits.
            if start_idx < len(self.messages) - 1:
                next_msg = self.messages[start_idx + 1]
                if next_msg.role == "tool":
                    # The next message is a tool result, but we're on a non-assistant
                    # or an assistant without tool_calls. Keep going back.
                    while start_idx > 0:
                        candidate = self.messages[start_idx]
                        if candidate.role == "assistant" and candidate.tool_calls:
                            break
                        start_idx -= 1

            recent_messages = self.messages[start_idx:]

        result = []
        for i, msg in enumerate(recent_messages):
            formatted = msg.to_llm_format()

            # Compress tool results older than threshold
            messages_from_end = len(recent_messages) - i
            if msg.role == "tool" and messages_from_end > _TOOL_COMPRESSION_THRESHOLD:
                formatted["content"] = self._compress_tool_result(formatted["content"])

            result.append(formatted)
        return result

    def _compress_tool_result(self, content: str) -> str:
        """Compress a tool result to a summary for older messages.

        Args:
            content: The JSON-encoded tool result content

        Returns:
            Compressed summary string
        """
        try:
            data = json.loads(content)
            if data.get("approval_state") or data.get("status") in {"created_incomplete", "outcome_unknown"}:
                return content
            if data.get("success"):
                result_data = data.get("data")
                if isinstance(result_data, list):
                    return json.dumps({"success": True, "_summary": f"{len(result_data)} items returned"})
                elif isinstance(result_data, dict):
                    # For single items, just note it was retrieved
                    name = result_data.get("name", "item")
                    return json.dumps({"success": True, "_summary": f"Retrieved: {name}"})
            return content[:200] + "..." if len(content) > 200 else content
        except json.JSONDecodeError, TypeError:
            return content[:200] + "..." if len(content) > 200 else content

    def add_pending_approval(self, approval: PendingApproval) -> None:
        """Add a pending approval request.

        Args:
            approval: The approval to add
        """
        self.pending_approvals[approval.id] = approval
        logger.info(f"Added pending approval {approval.id} for tool {approval.tool_name}")

    def get_pending_approval(self, approval_id: str) -> PendingApproval | None:
        """Get a pending approval by ID.

        Args:
            approval_id: The approval ID to look up

        Returns:
            The PendingApproval or None if not found
        """
        approval = self.pending_approvals.get(approval_id)
        if approval and approval.is_expired:
            logger.debug(f"Approval {approval_id} is expired, removing")
            self.reject_approval(approval_id, "approval expired")
            return None
        return approval

    def remove_approval(self, approval_id: str) -> bool:
        """Remove an approval (after execution or rejection).

        Args:
            approval_id: The approval ID to remove

        Returns:
            True if removed, False if not found
        """
        if approval_id in self.pending_approvals:
            del self.pending_approvals[approval_id]
            logger.debug(f"Removed approval {approval_id}")
            return True
        return False

    def claim_pending_approval(self, approval_id: str) -> PendingApproval | None:
        """Take a valid approval out of the retryable pending set."""
        approval = self.get_pending_approval(approval_id)
        if approval is not None:
            self.remove_approval(approval_id)
        return approval

    def update_tool_message(self, tool_call_id: str, new_content: str) -> bool:
        """Update a tool message's content by tool_call_id.

        This is used to replace placeholder "pending_approval" messages with
        actual tool results after user approves an action.

        Uses an internal index for O(1) lookup instead of iterating messages.

        Args:
            tool_call_id: The tool_call_id to find and update
            new_content: The new content to set

        Returns:
            True if message was found and updated, False otherwise
        """
        msg = self._tool_message_index.get(tool_call_id)
        if msg:
            msg.content = new_content
            logger.debug(f"Updated tool message for tool_call_id={tool_call_id}")
            return True
        logger.debug(f"Tool message not found for tool_call_id={tool_call_id}")
        return False

    def get_tool_call_id_for_approval(self, approval_id: str) -> str | None:
        """Find the tool_call_id associated with a pending approval.

        Uses the tool_call_id stored in the PendingApproval object.

        Args:
            approval_id: The approval ID to look up

        Returns:
            The tool_call_id or None if not found
        """
        approval = self.pending_approvals.get(approval_id)
        if approval:
            return approval.tool_call_id
        return None

    def list_pending_approvals(self) -> list[PendingApproval]:
        """List all non-expired pending approvals.

        Returns:
            List of valid PendingApproval objects
        """
        self.cleanup_expired()
        return list(self.pending_approvals.values())

    def cleanup_expired(self) -> int:
        """Auto-reject all expired approvals, updating history.

        Returns:
            Number of approvals rejected
        """
        expired = [approval for approval in self.pending_approvals.values() if approval.is_expired]
        if expired:
            return self._auto_reject_approvals(expired, "approval expired")
        return 0

    def auto_reject_all_pending(self, reason: str = "superseded by new message") -> int:
        """Auto-reject all pending approvals, updating history to show rejection.

        Called when user sends a new message, which supersedes any pending approvals.
        Records the rejections for context injection in the next LLM call.

        Args:
            reason: Reason for rejection shown in history

        Returns:
            Number of approvals rejected
        """
        if not self.pending_approvals:
            return 0

        # Capture the approvals before they're removed
        approvals_to_reject = list(self.pending_approvals.values())

        # Record these as auto-rejections for context injection
        for approval in approvals_to_reject:
            self._recent_auto_rejections.append(
                ApprovalOutcome(
                    tool_name=approval.tool_name,
                    outcome="auto_rejected",
                    item_name=approval.display_info.item_name if approval.display_info else None,
                )
            )

        return self._auto_reject_approvals(approvals_to_reject, reason)

    def consume_auto_rejections(self) -> list[ApprovalOutcome]:
        """Get and clear the list of recent auto-rejections.

        Used by the orchestrator to build context for the LLM about
        actions that were dismissed when the user sent a new message.

        Returns:
            List of ApprovalOutcome objects representing auto-rejected actions
        """
        rejections = self._recent_auto_rejections
        self._recent_auto_rejections = []
        return rejections

    def reject_approval(self, approval_id: str, reason: str) -> bool:
        """Reject a single approval and update history to show rejection.

        This is the preferred method for rejecting approvals as it handles both
        updating the tool message in history and removing from pending.

        Args:
            approval_id: ID of the approval to reject
            reason: Reason for rejection shown in history

        Returns:
            True if approval was found and rejected, False otherwise
        """
        approval = self.pending_approvals.get(approval_id)
        if not approval:
            return False

        # Update the tool message in history to show rejection
        tool_call_id = self.get_tool_call_id_for_approval(approval_id)
        if tool_call_id:
            rejection_message = json.dumps(
                {
                    "success": False,
                    "rejected": True,
                    "reason": reason,
                    "message": f"Action '{approval.tool_name}' was rejected: {reason}",
                }
            )
            self.update_tool_message(tool_call_id, rejection_message)

        del self.pending_approvals[approval_id]
        logger.info(f"Rejected approval {approval_id} for tool {approval.tool_name}: {reason}")
        return True

    def _auto_reject_approvals(self, approvals: list[PendingApproval], reason: str) -> int:
        """Internal method to reject a list of approvals and update history.

        Args:
            approvals: List of approvals to reject
            reason: Reason for rejection

        Returns:
            Number of approvals rejected
        """
        rejected_count = 0
        for approval in approvals:
            if self.reject_approval(approval.id, f"automatically rejected: {reason}"):
                rejected_count += 1

        if rejected_count:
            logger.debug(f"Auto-rejected {rejected_count} pending approvals: {reason}")

        return rejected_count

    def clear(self) -> None:
        """Clear all messages, pending approvals, and indexes."""
        self.session_id = uuid.uuid4().hex[:12]
        self.messages.clear()
        self.pending_approvals.clear()
        self.observations.clear()
        self.unresolved_creates.clear()
        self.receipt_refs.clear()
        self.outcomes.clear()
        self._tool_message_index.clear()
        self._recent_auto_rejections.clear()
        logger.info("Cleared chat session")


def create_approval_id() -> str:
    """Generate a unique approval ID."""
    return str(uuid.uuid4())
