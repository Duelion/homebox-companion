"""FastAPI router for chat API endpoints.

This module provides SSE streaming chat endpoints and approval management
for the conversational assistant.

Uses the refactored service architecture:
- ChatOrchestrator: Thin facade for chat flow
- ChatTools: Centralized tool execution
- ChatSession: Pure state management
- ApprovalService: Approval lifecycle handling
- SessionStoreProtocol: Pluggable session storage
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from starlette.types import Receive, Scope, Send

from homebox_companion.chat.approvals import ApprovalService
from homebox_companion.chat.orchestrator import ChatOrchestrator
from homebox_companion.chat.session import ChatSession
from homebox_companion.chat.stream import StreamEmitter
from homebox_companion.chat.tools import ChatTools
from homebox_companion.core.exceptions import HomeboxCompanionError
from homebox_companion.homebox.client import HomeboxGateway

from ..dependencies import get_session, get_verified_gateway
from .auth import RateLimiter

router = APIRouter()

# Chat rate limiter (separate from login limiter)
_chat_limiter = RateLimiter()


def get_bound_executor(
    request: Request,
    gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)],
    session: Annotated[ChatSession, Depends(get_session)],
) -> ChatTools:
    return ChatTools(gateway, session, request.app.state.receipts)


class ChatMessageRequest(BaseModel):
    """Request body for sending a chat message."""

    message: str


class ApprovalResponse(BaseModel):
    """Response for approval actions."""

    success: bool
    message: str | None = None


class ApproveRequest(BaseModel):
    """Optional request body for approve action with modified parameters."""

    parameters: dict[str, Any] | None = None
    confirm_delete: bool = False


def _claim_session(session: ChatSession, operation: str) -> None:
    if not session.begin_operation(operation):
        raise HTTPException(status_code=409, detail="A chat operation is already in progress for this session")


class _SessionEventSourceResponse(EventSourceResponse):
    """Keep the session claimed for the entire ASGI response lifetime."""

    session: ChatSession

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.session.end_operation("message")


async def _event_generator(
    orchestrator: ChatOrchestrator,
    user_message: str,
):
    """Generate SSE events from orchestrator.

    Args:
        orchestrator: The chat orchestrator
        user_message: User's message content

    Yields:
        SSE formatted events
    """
    try:
        async for event in orchestrator.process_message(user_message):
            # sse_starlette expects data as a string - must JSON-serialize dicts
            yield {
                "event": event.type.value,
                "data": json.dumps(event.data),
            }
    except HomeboxCompanionError as exc:
        logger.warning("Chat stream failed: {}", exc.error_code)
        yield {
            "event": "error",
            "data": json.dumps({"message": exc.user_message, "code": exc.error_code}),
        }
        yield {"event": "done", "data": json.dumps({})}
    except Exception:
        logger.error("Event generation failed")
        yield {
            "event": "error",
            "data": json.dumps({"message": "Chat processing failed. Please retry.", "code": "CHAT_ERROR"}),
        }
        yield {
            "event": "done",
            "data": json.dumps({}),
        }


@router.post("/chat/messages")
async def send_message(
    request: ChatMessageRequest,
    client_request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
    executor: Annotated[ChatTools, Depends(get_bound_executor)],
) -> EventSourceResponse:
    """Send a message and receive SSE stream of events.

    The response is a Server-Sent Events stream with the following event types:
    - text: Streaming text chunk {"content": string}
    - tool_start: Tool execution started {"tool": string, "params": object}
    - tool_result: Tool result {"tool": string, "result": object}
    - approval_required: Write action needs approval
        {"id": string, "tool": string, "params": object}
    - error: Error occurred {"message": string}
    - done: Stream complete {}

    Args:
        request: The chat message request
        session: Chat session for this user
        executor: Shared ChatTools instance

    Returns:
        EventSourceResponse with streaming events
    """
    app_settings = client_request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    # Rate limit chat messages to prevent LLM cost abuse
    _chat_limiter.check(client_request, app_settings.chat_rate_limit_rpm, context="chat messages")

    # Create orchestrator with injected dependencies
    orchestrator = ChatOrchestrator(session=session, executor=executor, app_settings=app_settings)
    _claim_session(session, "message")

    try:
        response = _SessionEventSourceResponse(
            _event_generator(orchestrator, request.message),
            media_type="text/event-stream",
        )
        response.session = session
        return response
    except BaseException:
        session.end_operation("message")
        raise


@router.get("/chat/pending")
async def list_pending_approvals(
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
) -> dict[str, Any]:
    """List pending approval requests for this session.

    Returns:
        Dict with 'approvals' list containing pending approval objects
    """
    app_settings = request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    _claim_session(session, "pending")
    try:
        approvals = session.list_pending_approvals()
    finally:
        session.end_operation("pending")

    return {
        "approvals": [a.to_dict() for a in approvals],
    }


@router.get("/chat/approvals/{approval_id}")
async def approval_status(
    approval_id: str,
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
    executor: Annotated[ChatTools, Depends(get_bound_executor)],
):
    if not request.app.state.settings.chat_enabled or request.app.state.settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat unavailable.")
    # This synchronous snapshot may run while the POST still owns the session.
    outcome = session.outcomes.get(approval_id)
    if outcome:
        if (outcome.get("data") or {}).get("status") == "outcome_unknown":
            data = executor.recover(approval_id)
            if data:
                return {
                    **outcome,
                    "data": data,
                    "success": data["status"] == "completed",
                    "error": data.get("message"),
                    "confirmation": None,
                }
        return outcome
    if session.get_pending_approval(approval_id):
        return {"approval_state": "pending", "success": False, "error": "Review the action and approve again."}
    return {
        "approval_state": "unavailable",
        "success": False,
        "error": "Session unavailable. Verify Homebox before retrying.",
    }


@router.post("/chat/approve/{approval_id}")
async def approve_action(
    approval_id: str,
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
    executor: Annotated[ChatTools, Depends(get_bound_executor)],
    body: ApproveRequest | None = None,
) -> JSONResponse:
    """Approve a pending action and execute it.

    Uses ApprovalService which handles:
    - Approval validation
    - Parameter merging
    - Tool execution via ChatTools
    - History update
    - Approval cleanup

    Args:
        approval_id: ID of the approval to approve
        session: Chat session for this user
        executor: Shared ChatTools instance
        body: Optional request body with modified parameters

    Returns:
        Result of the action execution
    """
    app_settings = request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    # Create approval service with injected executor
    approval_service = ApprovalService(session, executor)

    # Get modified params if provided
    modified_params = body.parameters if body and body.parameters else None

    _claim_session(session, "approve")
    try:
        # Use approval service for atomic execution (validates approval internally)
        result, approval = await approval_service.execute(
            approval_id=approval_id,
            confirm_delete=bool(body and body.confirm_delete),
            modified_params=modified_params,
        )

        # Generate confirmation message
        confirmation = StreamEmitter.confirmation_message(
            tool_name=approval.tool_name,
            success=result.success,
            data=result.data,
            error=result.error,
            display_info=approval.display_info,
        )

        if result.metadata and result.metadata.get("warning"):
            confirmation += " " + result.metadata["warning"]

        if approval_id in session.outcomes:
            session.outcomes[approval_id]["confirmation"] = confirmation
        # Log successful approval execution for audit trail
        logger.info(
            f"Approved action executed: {approval.tool_name} (approval_id={approval_id}, success={result.success})"
        )

        return JSONResponse(
            content={
                "approval_state": "pending" if session.get_pending_approval(approval_id) else "consumed",
                "success": result.success,
                "tool": approval.tool_name,
                "data": result.data,
                "error": result.error,
                "confirmation": confirmation,
            }
        )

    except ValueError as e:
        # Approval not found or expired
        raise HTTPException(status_code=404, detail=str(e)) from e

    except HomeboxCompanionError:
        # The central handler maps auth and upstream failures to safe status codes and messages.
        logger.error(f"Approved action execution failed: {approval_id}")
        raise

    except Exception:
        logger.error(f"Approved action execution failed: {approval_id}")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "Action failed unexpectedly",
                "tool": None,
                "confirmation": "✗ Action failed unexpectedly",
            },
        )
    finally:
        session.end_operation("approve")


@router.post("/chat/reject/{approval_id}")
async def reject_action(
    approval_id: str,
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
) -> ApprovalResponse:
    """Reject a pending action.

    Args:
        approval_id: ID of the approval to reject
        session: Chat session for this user

    Returns:
        Success status
    """
    app_settings = request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    _claim_session(session, "reject")
    try:
        # Use the session's reject_approval method which handles history update
        if not session.reject_approval(approval_id, "user rejected"):
            raise HTTPException(status_code=404, detail="Approval not found or expired")
    finally:
        session.end_operation("reject")

    # Log rejection for audit trail
    logger.info(f"Action rejected by user: approval_id={approval_id}")

    return ApprovalResponse(success=True, message="Action rejected")


@router.delete("/chat/history")
async def clear_history(
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
) -> ApprovalResponse:
    """Clear conversation history for this session.

    Returns:
        Success status
    """
    app_settings = request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    _claim_session(session, "clear")
    try:
        session.clear()
    finally:
        session.end_operation("clear")

    # Note: LLM debug logs are now managed by loguru with automatic retention,
    # so we don't clear them here. They provide cross-session debugging value.

    return ApprovalResponse(success=True, message="History cleared")


@router.get("/chat/status")
async def get_session_status(
    request: Request,
    session: Annotated[ChatSession, Depends(get_session)],
) -> dict[str, Any]:
    """Get session status for frontend synchronization.

    Returns the session ID and message count so the frontend can detect
    when the backend session has been reset (e.g., server restart, TTL expiry).
    If the frontend's stored session ID doesn't match, it should clear its
    local messages to avoid showing stale history.

    Returns:
        Dict with session_id and message_count
    """
    app_settings = request.app.state.settings
    if not app_settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat feature is disabled")
    if app_settings.demo_mode:
        raise HTTPException(status_code=403, detail="Chat is disabled in demo mode")

    return {
        "session_id": session.session_id,
        "message_count": len(session.messages),
    }


@router.get("/chat/health")
async def chat_health(request: Request) -> dict[str, Any]:
    """Health check for chat API.

    Returns:
        Status information about the chat service
    """
    return {
        "status": "healthy" if request.app.state.settings.chat_enabled else "disabled",
        "chat_enabled": request.app.state.settings.chat_enabled,
        "max_history": request.app.state.settings.chat_max_history,
        "approval_timeout_seconds": request.app.state.settings.chat_approval_timeout,
    }
