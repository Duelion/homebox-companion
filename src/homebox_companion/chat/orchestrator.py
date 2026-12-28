"""Chat orchestrator - thin facade for LLM interactions with tool calling.

This module provides the orchestration layer that coordinates:
- LLM communication via LLMClient
- Tool execution via ChatTools
- Session state via ChatSession
- Event generation via StreamEmitter

The orchestrator is intentionally thin - it delegates to focused
components rather than implementing logic directly.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from pydantic import ValidationError

from homebox_companion.core.llm_logging import log_chat
from homebox_companion.core.logging import diagnostic_guard

from ..core.config import Settings, settings
from ..inventory.dispatch import QueryError
from .llm_client import LLMClient, TokenUsage
from .session import ChatSession, PendingApproval, create_approval_id
from .stream import ChatEvent, StreamEmitter
from .tools import CHAT, ChatTools
from .types import ChatMessage, ToolCall

# Maximum recursion depth for tool call continuations
# Prevents infinite loops if LLM keeps making tool calls
MAX_TOOL_RECURSION_DEPTH = 25


def tool_timeout(name: str) -> float:
    operation = CHAT.get(name)
    return operation.timeout if operation else 60


# =============================================================================
# HELPER DATA CLASSES
# =============================================================================


@dataclass
class ToolExecution:
    """Result of a single tool execution with timing info.

    Used internally by the orchestrator to collect parallel execution results
    and process them in order.
    """

    tc: ToolCall
    result: Any  # ToolResult, but using Any to avoid import in dataclass
    elapsed_ms: float


# =============================================================================
# STREAM TOOL CALL ACCUMULATOR
# =============================================================================


@dataclass
class ToolCallAccumulator:
    """Accumulates streaming tool call chunks into complete ToolCall objects.

    LLM streaming responses deliver tool calls in fragments across multiple
    chunks. This class collects those fragments and reconstructs complete
    ToolCall objects when the stream ends.

    Example:
        >>> accumulator = ToolCallAccumulator()
        >>> for chunk in stream:
        ...     if chunk.tool_calls:
        ...         for tc_delta in chunk.tool_calls:
        ...             accumulator.add_chunk(tc_delta)
        >>> tool_calls = accumulator.build()
    """

    _chunks: dict[int, dict[str, str]] = field(default_factory=dict)

    def add_chunk(self, tc_delta: Any) -> None:
        """Add a streaming tool call chunk.

        Args:
            tc_delta: The delta chunk from the stream (has index, id, function attrs).
        """
        idx = tc_delta.index
        if idx not in self._chunks:
            self._chunks[idx] = {"id": "", "name": "", "arguments": ""}

        if tc_delta.id:
            self._chunks[idx]["id"] = tc_delta.id
        if tc_delta.function and tc_delta.function.name:
            self._chunks[idx]["name"] = tc_delta.function.name
        if tc_delta.function and tc_delta.function.arguments:
            self._chunks[idx]["arguments"] += tc_delta.function.arguments

    def add_complete(self, idx: int, tc: Any) -> None:
        """Add a complete tool call (for non-incremental streaming).

        Args:
            idx: Index of the tool call.
            tc: Complete tool call object from non-streaming response.
        """
        if idx not in self._chunks:
            self._chunks[idx] = {
                "id": getattr(tc, "id", ""),
                "name": (tc.function.name if hasattr(tc, "function") and tc.function else ""),
                "arguments": (tc.function.arguments if hasattr(tc, "function") and tc.function else ""),
            }

    def build(self) -> tuple[list[ToolCall], list[tuple[str, str]]]:
        """Build complete ToolCall objects from accumulated chunks.

        Returns:
            Tuple of (valid_tool_calls, incomplete_tool_calls).
            incomplete_tool_calls is a list of (id, error_message) tuples for
            tool calls that couldn't be parsed, allowing the caller to send
            error responses to the LLM.
        """
        if not self._chunks:
            return [], []

        tool_calls = []
        incomplete: list[tuple[str, str]] = []

        for idx in sorted(self._chunks.keys()):
            tc_data = self._chunks[idx]

            # Check for incomplete tool calls
            if not tc_data["name"]:
                if tc_data["id"]:
                    # Has ID but no name - LLM expects a response
                    incomplete.append((tc_data["id"], "Tool call incomplete: missing tool name"))
                    logger.warning("[CHAT] Missing tool name")
                else:
                    # No ID and no name - can't respond, just log
                    logger.warning(
                        f"[CHAT] Skipping malformed tool call chunk at index {idx}: missing both id and name"
                    )
                continue

            if not tc_data["id"]:
                # Has name but no ID - unusual, log and skip
                logger.warning("[CHAT] Missing tool call ID")
                continue

            # Parse arguments JSON into dict
            try:
                args = json.loads(tc_data["arguments"]) if tc_data["arguments"] else {}
            except json.JSONDecodeError as e:
                # Has ID but invalid arguments - send error response
                incomplete.append((tc_data["id"], f"Failed to parse arguments: {e}"))
                logger.warning("[CHAT] Failed to parse tool arguments")
                continue

            tool_calls.append(ToolCall(id=tc_data["id"], name=tc_data["name"], arguments=args))

        # Deduplicate tool calls (LLM sometimes generates duplicates)
        tool_calls = self._deduplicate_tool_calls(tool_calls)

        return tool_calls, incomplete

    def _deduplicate_tool_calls(self, tool_calls: list[ToolCall]) -> list[ToolCall]:
        """Remove duplicate tool calls (same name + same arguments).

        LLMs occasionally generate duplicate tool calls in the same response,
        which can cause issues like trying to delete the same item twice.
        This method filters out duplicates while preserving the first occurrence.

        Args:
            tool_calls: List of tool calls to deduplicate.

        Returns:
            Deduplicated list of tool calls.
        """
        if len(tool_calls) <= 1:
            return tool_calls

        seen: set[str] = set()
        unique_calls: list[ToolCall] = []
        duplicates: list[tuple[str, dict]] = []

        for tc in tool_calls:
            # Create a unique key from tool name + sorted JSON of arguments
            # Sort dict keys for consistent comparison
            key = f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True)}"

            if key not in seen:
                seen.add(key)
                unique_calls.append(tc)
            else:
                duplicates.append((tc.name, tc.arguments))

        if duplicates:
            logger.warning(f"[CHAT] Removed {len(duplicates)} duplicate tool calls")

        return unique_calls


# =============================================================================
# ORCHESTRATOR
# =============================================================================


class ChatOrchestrator:
    """Coordinates chat flow between LLM, tools, and session.

    This class is a thin facade that delegates to focused components:
    - LLMClient: LLM communication
    - ChatTools: Tool discovery and execution
    - ChatSession: State management
    - StreamEmitter: Event generation

    The orchestrator handles:
    - User message processing
    - LLM response streaming
    - Tool call routing (auto-execute READ, queue WRITE for approval)
    - Recursive tool call handling

    Example:
        >>> orchestrator = ChatOrchestrator(session, executor, llm, emitter)
        >>> async for event in orchestrator.process_message("List items"):
        ...     yield event.to_sse()
    """

    def __init__(
        self,
        session: ChatSession,
        executor: ChatTools,
        llm: LLMClient | None = None,
        emitter: StreamEmitter | None = None,
        app_settings: Settings | None = None,
    ):
        """Initialize the orchestrator with required components.

        Args:
            session: ChatSession for conversation state.
            executor: ChatTools for tool discovery and execution.
            llm: LLMClient for LLM calls. Created if not provided.
            emitter: StreamEmitter for event generation. Created if not provided.
            app_settings: App configuration. Defaults to library settings.
        """
        self._session = session
        self._executor = executor
        self._llm = llm or LLMClient()
        self._emitter = emitter or StreamEmitter()
        self._settings = app_settings or settings

    # =========================================================================
    # HELPER METHODS
    # =========================================================================

    async def process_message(
        self,
        user_message: str,
    ) -> AsyncGenerator[ChatEvent]:
        """Process a user message and yield streaming events.

        This is the main entry point for chat interactions. It:
        1. Adds the user message to history
        2. Auto-rejects any pending approvals (superseded)
        3. Builds context for any approval outcomes
        4. Calls the LLM with streaming
        5. Handles tool calls (auto-execute READ, queue WRITE)
        6. Yields SSE events throughout

        Args:
            user_message: The user's message content.

        Yields:
            ChatEvent objects for SSE streaming.
        """
        if not self._settings.chat_enabled:
            yield self._emitter.error("Chat feature is disabled")
            return

        # TRACE: Log the start of a new conversation turn
        logger.trace("[CHAT] === NEW MESSAGE ===")

        logger.trace(f"[CHAT] Session state: {len(self._session.messages)} messages in history")

        # Add user message to history
        self._session.add_message(ChatMessage(role="user", content=user_message))

        # Auto-reject any pending approvals - user's new message supersedes them
        rejected_count = self._session.auto_reject_all_pending("superseded by new message")
        if rejected_count:
            logger.debug(f"[CHAT] Auto-rejected {rejected_count} pending approvals")

        # Only server-owned tool history can describe an approval outcome.
        self._session.consume_auto_rejections()
        system_prompt = self._llm.get_system_prompt()
        messages = [{"role": "system", "content": system_prompt + self._session.outcome_context()}]
        history = self._session.get_history()
        messages.extend(history)

        # TRACE: Log conversation context
        logger.trace(f"[CHAT] Sending {len(history)} history messages to LLM")

        # Get tool schemas
        tools = self._executor.get_tool_schemas(include_write=True)

        # Call LLM with streaming
        try:
            stream = self._llm.complete_stream(messages, tools)
            async for event in self._handle_stream(stream, tools, messages):
                yield event
        except Exception as e:
            logger.error("LLM call failed ({})", type(e).__name__)
            yield self._emitter.error("The LLM provider request failed. Please try again.")
            yield self._emitter.done()
            return
        finally:
            self._session.scrub_tool_history()

        yield self._emitter.done()

    # =========================================================================
    # STREAM HANDLING
    # =========================================================================

    async def _handle_stream(
        self,
        stream: AsyncGenerator[Any],
        tools: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        depth: int = 0,
    ) -> AsyncGenerator[ChatEvent]:
        """Handle a streaming LLM response.

        Accumulates chunks, yields text events, and handles tool calls.

        Args:
            stream: Streaming response from LLM.
            tools: Tool definitions for recursive calls.
            messages: Messages array sent to LLM (for logging).
            depth: Current recursion depth.

        Yields:
            ChatEvent objects.
        """
        content_chunks: list[str] = []
        accumulator = ToolCallAccumulator()
        usage_info: TokenUsage | None = None
        # Track if we've received a complete message (non-incremental providers)
        seen_complete_message = False

        start_time = time.perf_counter()
        chunk_count = 0

        try:
            async for chunk in stream:
                chunk_count += 1

                if not hasattr(chunk, "choices") or not chunk.choices:
                    # Some providers send usage-only chunks at the end
                    if hasattr(chunk, "usage") and chunk.usage:
                        usage_info = TokenUsage(
                            prompt_tokens=chunk.usage.prompt_tokens,
                            completion_tokens=chunk.usage.completion_tokens,
                            total_tokens=chunk.usage.total_tokens,
                        )
                    continue

                choice = chunk.choices[0]

                # Handle content from delta (standard streaming)
                if hasattr(choice, "delta") and choice.delta:
                    delta = choice.delta
                    if hasattr(delta, "content") and delta.content:
                        content_chunks.append(delta.content)
                        yield self._emitter.text(delta.content)

                    # Accumulate tool call chunks
                    if hasattr(delta, "tool_calls") and delta.tool_calls:
                        for tc_delta in delta.tool_calls:
                            accumulator.add_chunk(tc_delta)

                # Handle content from message (non-incremental streaming)
                # Only process once to avoid duplicate content
                if not seen_complete_message and hasattr(choice, "message") and choice.message:
                    message = choice.message
                    if hasattr(message, "content") and message.content:
                        seen_complete_message = True
                        content_chunks.append(message.content)
                        yield self._emitter.text(message.content)

                    if hasattr(message, "tool_calls") and message.tool_calls:
                        for idx, tc in enumerate(message.tool_calls):
                            accumulator.add_complete(idx, tc)

                # Capture usage from chunk
                if hasattr(chunk, "usage") and chunk.usage:
                    usage_info = TokenUsage(
                        prompt_tokens=chunk.usage.prompt_tokens,
                        completion_tokens=chunk.usage.completion_tokens,
                        total_tokens=chunk.usage.total_tokens,
                    )

        except Exception as e:
            with diagnostic_guard():
                log_chat(
                    message_count=len(messages),
                    tool_count=len(tools or []),
                    content_length=0,
                    tool_call_count=0,
                    model=LLMClient.get_resolved_model(),
                    latency_ms=int((time.perf_counter() - start_time) * 1000),
                    error_type=type(e).__name__,
                )
            logger.error("[CHAT] LLM streaming failed ({})", type(e).__name__)
            yield self._emitter.error("The LLM provider stream failed. Please try again.")
            return

        elapsed_ms = (time.perf_counter() - start_time) * 1000
        logger.trace(f"[CHAT] Streaming completed in {elapsed_ms:.0f}ms - {chunk_count} chunks received")

        # Emit usage event if available
        if usage_info:
            yield self._emitter.usage(usage_info)

        # Reconstruct full content
        full_content = "".join(content_chunks)

        # Build tool calls from accumulator
        tool_calls, incomplete_calls = accumulator.build()

        with diagnostic_guard():
            log_chat(
                message_count=len(messages),
                tool_count=len(tools or []),
                content_length=len(full_content),
                tool_call_count=len(tool_calls),
                latency_ms=int(elapsed_ms),
                model=LLMClient.get_resolved_model(),
                usage=usage_info,
            )

        # Add error responses for incomplete tool calls so LLM doesn't hang
        # waiting for responses it will never receive
        for tc_id, error_msg in incomplete_calls:
            error_dict = {"success": False, "error": error_msg}
            self._session.add_message(
                ChatMessage(
                    role="tool",
                    content=json.dumps(error_dict),
                    tool_call_id=tc_id,
                )
            )
            yield self._emitter.error(f"Tool call error: {error_msg}")

        # Handle bulk create lead-in
        if not full_content and tool_calls:
            create_calls = [tc for tc in tool_calls if tc.name == "create_item"]
            if len(create_calls) > 1:
                full_content = f"I'll create {len(create_calls)} sample items for you..."
                yield self._emitter.text(full_content)

        # Handle tool calls or store message
        if tool_calls:
            async for event in self._handle_tool_calls(full_content, tool_calls, tools, depth):
                yield event
        else:
            self._session.add_message(ChatMessage(role="assistant", content=full_content, tool_calls=None))

    # =========================================================================
    # TOOL HANDLING
    # =========================================================================

    def _record_tool_result(self, tool_call_id: str, content: str) -> None:
        """Replace an interruption placeholder, or add a result if none exists."""
        if not self._session.update_tool_message(tool_call_id, content):
            self._session.add_message(ChatMessage(role="tool", content=content, tool_call_id=tool_call_id))

    async def _handle_tool_calls(
        self,
        content: str,
        tool_calls: list[ToolCall],
        tools: list[dict[str, Any]],
        depth: int = 0,
    ) -> AsyncGenerator[ChatEvent]:
        """Handle LLM tool calls.

        Args:
            content: Assistant message content.
            tool_calls: List of ToolCall objects (already parsed).
            tools: Tool definitions for recursive calls.
            depth: Current recursion depth.

        Yields:
            ChatEvent objects.
        """
        # The recovery response below must not call tools; stop rather than recover again
        if depth > MAX_TOOL_RECURSION_DEPTH:
            logger.warning("[CHAT] Ignoring tool calls in the recursion-limit recovery response")
            self._session.add_message(ChatMessage(role="assistant", content=content, tool_calls=None))
            yield self._emitter.error("Tool limit reached. Please try a simpler request.")
            return

        # Safety check: prevent infinite recursion
        if depth >= MAX_TOOL_RECURSION_DEPTH:
            logger.warning(f"[CHAT] Max tool recursion depth ({MAX_TOOL_RECURSION_DEPTH}) reached")
            # Add feedback to conversation so LLM can explain to user
            self._session.add_message(
                ChatMessage(
                    role="system",
                    content=(
                        "SYSTEM ALERT: Tool recursion limit reached. You've made too many "
                        "sequential tool calls without completing the task. Stop calling "
                        "tools now and explain to the user what happened: what you were "
                        "trying to do, how far you got, and suggest they break the request "
                        "into smaller parts (e.g., update items in batches of 5)."
                    ),
                )
            )
            # Let LLM generate a response WITHOUT tools so it can explain
            system_prompt = self._llm.get_system_prompt()
            messages = [{"role": "system", "content": system_prompt + self._session.outcome_context()}]
            messages.extend(self._session.get_history())
            try:
                stream = self._llm.complete_stream(messages, tools=None)
                # Pass depth + 1 to prevent any further recursion even if LLM
                # somehow returns tool calls (shouldn't happen with tools=None)
                async for event in self._handle_stream(stream, [], messages, depth + 1):
                    yield event
            except Exception:
                logger.error("LLM recovery response failed")
                yield self._emitter.error(
                    "Tool limit reached and couldn't generate explanation. Please try a simpler request."
                )
            return

        # Add assistant message with tool_calls BEFORE executing
        self._session.add_message(ChatMessage(role="assistant", content=content, tool_calls=tool_calls))
        # Every call needs a result in LLM history, even if the response is
        # cancelled while a tool is running or approval details are loading.
        for tc in tool_calls:
            self._session.add_message(
                ChatMessage(
                    role="tool",
                    content=json.dumps(
                        {"success": False, "error": "Tool handling was interrupted before a result was available."}
                    ),
                    tool_call_id=tc.id,
                )
            )

        # Categorize tools: READ (parallel), WRITE (approval), unknown (error)
        read_calls: list[ToolCall] = []
        write_calls: list[ToolCall] = []
        unknown_calls: list[ToolCall] = []

        invalid_writes: list[tuple[ToolCall, ValidationError]] = []

        for tc in tool_calls:
            tool = self._executor.get_tool(tc.name)
            if not tool:
                unknown_calls.append(tc)
            elif not self._executor.requires_approval(tc.name):
                read_calls.append(tc)
            else:
                # Reject invalid writes before showing an approval card the
                # user could approve only for execution to fail.
                try:
                    tool.Params(**tc.arguments)
                except ValidationError as e:
                    invalid_writes.append((tc, e))
                else:
                    write_calls.append(tc)

        # Handle unknown tools first (add error messages to history)
        for tc in unknown_calls:
            error_dict = {"success": False, "error": f"Unknown tool: {tc.name}"}
            self._record_tool_result(tc.id, json.dumps(error_dict))
            yield self._emitter.error(f"Unknown tool: {tc.name}")

        # Invalid writes go back to the model so it can correct the call
        for tc, error in invalid_writes:
            logger.warning("Rejected tool call before approval")
            self._record_tool_result(
                tc.id,
                json.dumps(
                    {
                        "success": False,
                        "error": "Invalid parameters: " + str([x["msg"] for x in error.errors(include_input=False)]),
                    }
                ),
            )

        # Preserve the evidence behind this turn, but start the approval
        # lifetime only once all sibling reads finish and chat can accept a POST.
        observations = (
            {k: v.copy() for k, v in self._session.observations.items()} if read_calls and write_calls else None
        )
        # Execute READ tools in parallel, preserving message order
        if read_calls:
            logger.debug(f"[CHAT] Executing {len(read_calls)} read tools in parallel")
            async for event in self._execute_tools_parallel(read_calls):
                yield event

        for tc in write_calls:
            async for event in self._queue_approval(tc.id, tc.name, tc.arguments, observations):
                yield event

        # Continue conversation if no approvals pending
        if not write_calls:
            async for event in self._continue_with_results(tools, depth + 1):
                yield event

    async def _execute_tools_parallel(
        self,
        tool_calls: list[ToolCall],
    ) -> AsyncGenerator[ChatEvent]:
        """Execute multiple READ tools in parallel, preserving message order.

        Executes tools concurrently for speed, but adds results to session
        history in the original tool_calls order to maintain LLM context integrity.

        Args:
            tool_calls: List of ToolCall objects to execute.

        Yields:
            Tool execution events (tool_start, tool_result).
        """
        # Emit tool_start events BEFORE execution begins
        # This allows the frontend to show loading spinners immediately
        for tc in tool_calls:
            yield self._emitter.tool_start(tc.name, tc.arguments, tc.id, tool_timeout(tc.name))

        async def run_tool(tc: ToolCall) -> ToolExecution:
            """Execute a single tool and capture result."""
            from .cards import ToolResult

            start_time = time.perf_counter()
            deadline = tool_timeout(tc.name)
            try:
                async with asyncio.timeout(deadline):
                    result = await self._executor.execute(tc.name, tc.arguments)
            except TimeoutError:
                logger.warning(f"[CHAT] Tool timed out after {deadline}s")
                result = ToolResult(success=False, error=f"Tool execution timed out after {deadline:g} seconds")
            except Exception:
                result = ToolResult(success=False, error="Tool execution failed. Check current access and IDs.")
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            return ToolExecution(tc=tc, result=result, elapsed_ms=elapsed_ms)

        # Each read has its own deadline so a timed-out sibling cannot discard
        # results from successful calls, including a longer inventory scan.
        tasks = [asyncio.create_task(run_tool(tc)) for tc in tool_calls]
        try:
            for task in asyncio.as_completed(tasks):
                execution = await task
                tc = execution.tc
                result_dict = execution.result.to_dict()
                self._record_tool_result(tc.id, json.dumps(result_dict))
                yield self._emitter.tool_result(tc.name, result_dict, tc.id)
        finally:
            for job in tasks:
                job.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _queue_approval(
        self,
        tool_call_id: str,
        tool_name: str,
        tool_args: dict[str, Any],
        observations: dict[str, dict[str, Any]] | None = None,
    ) -> AsyncGenerator[ChatEvent]:
        """Queue a write tool for approval.

        Args:
            tool_call_id: ID of the tool call.
            tool_name: Name of the tool.
            tool_args: Tool arguments.

        Yields:
            Approval required event.
        """
        try:
            display_info, baseline = await self._executor.preview(tool_name, tool_args, observations)
        except QueryError as exc:
            self._record_tool_result(tool_call_id, json.dumps({"success": False, "error": str(exc)}))
            yield self._emitter.error(str(exc))
            return
        tool = self._executor.get_tool(tool_name)
        if tool is None:
            raise QueryError("Unknown operation.")
        normalized_args = tool.Params(**tool_args).model_dump(exclude_unset=True, exclude_none=True)

        approval_id = create_approval_id()
        approval = PendingApproval(
            id=approval_id,
            tool_name=tool_name,
            parameters=normalized_args,
            tool_call_id=tool_call_id,  # Store for efficient lookup later
            display_info=display_info,
            baseline=baseline,
            identity_scope=self._executor.identity_scope,
            group_id=self._executor.group_id,
        )
        self._session.add_pending_approval(approval)

        # Add placeholder tool result (OpenAI API requirement)
        self._record_tool_result(
            tool_call_id,
            json.dumps(
                {
                    "status": "awaiting_approval",
                    "approval_id": approval_id,
                    "message": f"Action '{tool_name}' queued for user approval. "
                    f"An approval badge is now visible to the user.",
                }
            ),
        )

        yield self._emitter.approval_required(approval)

    async def _continue_with_results(
        self,
        tools: list[dict[str, Any]],
        depth: int,
    ) -> AsyncGenerator[ChatEvent]:
        """Continue conversation after tool execution.

        Args:
            tools: Tool definitions.
            depth: Current recursion depth.

        Yields:
            Additional chat events.
        """
        system_prompt = self._llm.get_system_prompt()
        messages = [{"role": "system", "content": system_prompt + self._session.outcome_context()}]
        messages.extend(self._session.get_history())

        try:
            stream = self._llm.complete_stream(messages, tools)
            async for event in self._handle_stream(stream, tools, messages, depth):
                yield event
        except Exception as e:
            logger.error("LLM continuation failed ({})", type(e).__name__)
            yield self._emitter.error("The LLM provider request failed. Please try again.")
