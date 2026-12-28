"""Unit tests for chat session and orchestrator.

These tests verify the chat module implementations using mocked dependencies.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_helpers import chat_tools

from homebox_companion.chat.orchestrator import ChatOrchestrator, ToolCallAccumulator
from homebox_companion.chat.session import ChatSession, PendingApproval, create_approval_id
from homebox_companion.chat.store import MemorySessionStore
from homebox_companion.chat.stream import ChatEvent, ChatEventType
from homebox_companion.chat.tools import ChatTools
from homebox_companion.chat.types import ChatMessage, ToolCall

# =============================================================================
# ChatMessage Tests
# =============================================================================


class TestChatMessage:
    """Tests for ChatMessage dataclass."""

    def test_assistant_message_with_tool_calls(self):
        """Assistant message with tool calls should include them."""
        msg = ChatMessage(
            role="assistant",
            content="Let me check that.",
            tool_calls=[
                ToolCall(id="tc1", name="list_locations", arguments={}),
            ],
        )
        result = msg.to_llm_format()

        assert result["role"] == "assistant"
        assert result["content"] == "Let me check that."
        assert len(result["tool_calls"]) == 1
        assert result["tool_calls"][0]["function"]["name"] == "list_locations"

    def test_tool_message_includes_call_id(self):
        """Tool message should include tool_call_id."""
        msg = ChatMessage(
            role="tool",
            content='{"success": true}',
            tool_call_id="tc1",
        )
        result = msg.to_llm_format()

        assert result["role"] == "tool"
        assert result["tool_call_id"] == "tc1"


# =============================================================================
# PendingApproval Tests
# =============================================================================


class TestPendingApproval:
    """Tests for PendingApproval dataclass."""

    def test_default_expiry_is_set(self):
        """Approval should have expiry based on settings."""
        approval = PendingApproval(
            id="ap1",
            tool_name="create_item",
            parameters={"name": "Test"},
        )

        assert approval.expires_at is not None
        assert approval.expires_at > approval.created_at

    def test_to_dict_includes_all_fields(self):
        """to_dict should include all relevant fields."""
        approval = PendingApproval(
            id="ap1",
            tool_name="create_item",
            parameters={"name": "Test"},
        )
        result = approval.to_dict()

        assert result["id"] == "ap1"
        assert result["tool_name"] == "create_item"
        assert result["parameters"] == {"name": "Test"}
        assert "created_at" in result
        assert "expires_at" in result
        assert "is_expired" in result


# =============================================================================
# ChatSession Tests
# =============================================================================


class TestChatSession:
    """Tests for ChatSession class."""

    def test_add_message_appends_to_history(self):
        """Messages should be appended to history."""
        session = ChatSession()
        session.add_message(ChatMessage(role="user", content="Hello"))
        session.add_message(ChatMessage(role="assistant", content="Hi there!"))

        assert len(session.messages) == 2
        assert session.messages[0].content == "Hello"
        assert session.messages[1].content == "Hi there!"

    def test_get_history_returns_llm_format(self):
        """get_history should return messages in LLM format."""
        session = ChatSession()
        message = ChatMessage(role="user", content="Hello")
        expected = {"role": "user", "content": "Hello"}
        assert message.to_llm_format() == expected
        session.add_message(message)
        history = session.get_history()

        assert history == [expected]

    def test_get_history_respects_limit(self):
        """get_history should respect max_messages limit."""
        session = ChatSession()
        for i in range(10):
            session.add_message(ChatMessage(role="user", content=f"Message {i}"))

        history = session.get_history(max_messages=3)

        assert len(history) == 3
        # Should get the most recent 3
        assert history[0]["content"] == "Message 7"
        assert history[2]["content"] == "Message 9"

    def test_get_pending_approval_returns_valid(self):
        """get_pending_approval should return valid approvals."""
        session = ChatSession()
        approval = PendingApproval(id="ap1", tool_name="test", parameters={})
        assert not approval.is_expired
        session.add_pending_approval(approval)
        assert "ap1" in session.pending_approvals
        assert session.pending_approvals["ap1"] == approval

        result = session.get_pending_approval("ap1")

        assert result == approval

    def test_get_pending_approval_removes_expired(self):
        """get_pending_approval should remove and return None for expired."""
        session = ChatSession()
        approval = PendingApproval(
            id="ap1",
            tool_name="test",
            parameters={},
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        assert approval.is_expired
        session.pending_approvals["ap1"] = approval

        result = session.get_pending_approval("ap1")

        assert result is None
        assert "ap1" not in session.pending_approvals

    def test_remove_approval_returns_true_when_found(self):
        """remove_approval should return True when approval exists."""
        session = ChatSession()
        session.pending_approvals["ap1"] = PendingApproval(id="ap1", tool_name="t", parameters={})

        result = session.remove_approval("ap1")

        assert result is True
        assert "ap1" not in session.pending_approvals

    def test_remove_approval_returns_false_when_not_found(self):
        """remove_approval should return False when approval doesn't exist."""
        session = ChatSession()

        result = session.remove_approval("nonexistent")

        assert result is False

    def test_cleanup_expired_removes_old_approvals(self):
        """cleanup_expired should remove all expired approvals."""
        session = ChatSession()
        session.pending_approvals["valid"] = PendingApproval(
            id="valid",
            tool_name="t",
            parameters={},
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.pending_approvals["expired1"] = PendingApproval(
            id="expired1",
            tool_name="t",
            parameters={},
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        session.pending_approvals["expired2"] = PendingApproval(
            id="expired2",
            tool_name="t",
            parameters={},
            expires_at=datetime.now(UTC) - timedelta(seconds=10),
        )

        removed = session.cleanup_expired()

        assert removed == 2
        assert "valid" in session.pending_approvals
        assert "expired1" not in session.pending_approvals
        assert "expired2" not in session.pending_approvals

    def test_clear_removes_all_data(self):
        """clear should remove all messages and approvals."""
        session = ChatSession()
        session.add_message(ChatMessage(role="user", content="Hello"))
        session.pending_approvals["ap1"] = PendingApproval(id="ap1", tool_name="t", parameters={})

        session.clear()

        assert len(session.messages) == 0
        assert len(session.pending_approvals) == 0


# =============================================================================
# Session Management Tests
# =============================================================================


class TestSessionManagement:
    """Tests for MemorySessionStore and session management."""

    def test_session_store_creates_new_session(self):
        """MemorySessionStore.get should create new session for unknown token."""
        store = MemorySessionStore()
        session = store.get("test-token-123")

        assert isinstance(session, ChatSession)

    def test_session_store_returns_same_session(self):
        """MemorySessionStore.get should return same session for same token."""
        store = MemorySessionStore()
        session1 = store.get("test-token-456")
        session2 = store.get("test-token-456")

        assert session1 is session2

    @staticmethod
    def _populated(store, scope):
        session = store.get(scope)
        session.add_message(ChatMessage(role="user", content="Private"))
        session.add_pending_approval(PendingApproval(id="pending", tool_name="create_item", parameters={}))
        return session

    @staticmethod
    def _assert_fresh(session, previous):
        assert isinstance(session, ChatSession)
        assert session is not previous
        assert session.messages == []
        assert session.pending_approvals == {}

    def test_session_store_delete_removes_session(self):
        store = MemorySessionStore()
        old = self._populated(store, "first")
        sibling = self._populated(store, "second")
        assert store.delete("first") is True
        assert store.delete("first") is False
        self._assert_fresh(store.get("first"), old)
        assert store.get("second") is sibling
        assert sibling.messages[0].content == "Private"
        assert sibling.get_pending_approval("pending") is not None

    def test_session_store_clear_all(self):
        store = MemorySessionStore()
        sessions = {key: self._populated(store, key) for key in ("one", "two", "three")}
        assert store.clear_all() == 3
        assert store.clear_all() == 0
        for key, previous in sessions.items():
            self._assert_fresh(store.get(key), previous)

    def test_session_expiry_tracks_each_scopes_last_access(self, monkeypatch):
        now = 1000
        monkeypatch.setattr("homebox_companion.chat.store.time", SimpleNamespace(time=lambda: now))
        store = MemorySessionStore(session_ttl=10)
        idle = self._populated(store, "idle")
        active = self._populated(store, "active")
        now += 7
        assert store.get("active") is active
        now += 5
        self._assert_fresh(store.get("idle"), idle)
        assert store.get("active") is active
        assert active.messages[0].content == "Private"

    def test_create_approval_id_is_unique(self):
        """create_approval_id should generate unique IDs."""
        ids = {create_approval_id() for _ in range(100)}

        assert len(ids) == 100  # All unique


# =============================================================================
# ChatEvent Tests
# =============================================================================


class TestChatEvent:
    """Tests for ChatEvent dataclass."""

    def test_to_sse_format(self):
        """to_sse should return proper SSE format."""
        event = ChatEvent(
            type=ChatEventType.TEXT,
            data={"content": "Hello"},
        )

        result = event.to_sse()

        assert "event: text\n" in result
        assert 'data: {"content": "Hello"}' in result


# =============================================================================
# ToolCallAccumulator Tests
# =============================================================================


def tool_delta(index, call_id, name, arguments):
    return SimpleNamespace(index=index, id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


class TestToolCallAccumulator:
    @pytest.mark.parametrize(
        ("second_name", "second_id", "keep_second"),
        [
            pytest.param("delete_item", "abc-123", False, id="duplicate"),
            pytest.param("delete_item", "def-456", True, id="different-arguments"),
            pytest.param("get_item", "abc-123", True, id="different-tools"),
        ],
    )
    def test_complete_calls(self, second_name, second_id, keep_second):
        accumulator = ToolCallAccumulator()
        accumulator.add_complete(0, tool_delta(0, "first", "delete_item", '{"item_id":"abc-123"}'))
        accumulator.add_complete(1, tool_delta(1, "second", second_name, json.dumps({"item_id": second_id})))
        expected = [ToolCall(id="first", name="delete_item", arguments={"item_id": "abc-123"})]
        if keep_second:
            expected.append(ToolCall(id="second", name=second_name, arguments={"item_id": second_id}))
        assert accumulator.build() == (expected, [])

    def test_reordered_nested_keys_keep_first_call(self):
        accumulator = ToolCallAccumulator()
        accumulator.add_complete(0, tool_delta(0, "first", "update_item", '{"id":"x","fields":{"a":1,"b":2}}'))
        accumulator.add_complete(1, tool_delta(1, "second", "update_item", '{"fields":{"b":2,"a":1},"id":"x"}'))
        assert accumulator.build() == (
            [ToolCall(id="first", name="update_item", arguments={"id": "x", "fields": {"a": 1, "b": 2}})],
            [],
        )

    def test_interleaved_fragments_preserve_index_and_arguments(self):
        accumulator = ToolCallAccumulator()
        accumulator.add_chunk(tool_delta(1, "second", "get_item", '{"item_id":"'))
        accumulator.add_chunk(tool_delta(0, "first", "get_location", '{"location_id":"'))
        accumulator.add_chunk(tool_delta(1, None, None, 'lamp"}'))
        accumulator.add_chunk(tool_delta(0, None, None, 'room"}'))
        assert accumulator.build() == (
            [
                ToolCall(id="first", name="get_location", arguments={"location_id": "room"}),
                ToolCall(id="second", name="get_item", arguments={"item_id": "lamp"}),
            ],
            [],
        )

    def test_malformed_arguments_do_not_discard_valid_sibling(self):
        accumulator = ToolCallAccumulator()
        accumulator.add_chunk(tool_delta(0, "bad", "delete_item", '{"item_id":'))
        accumulator.add_chunk(tool_delta(1, "good", "list_items", "{}"))
        calls, incomplete = accumulator.build()
        assert calls == [ToolCall(id="good", name="list_items", arguments={})]
        (failure,) = incomplete
        assert failure[0] == "bad" and "parse" in failure[1]

    def test_deduplication_handles_empty_list(self):
        assert ToolCallAccumulator().build() == ([], [])

    def test_deduplication_handles_single_call(self):
        accumulator = ToolCallAccumulator()
        accumulator.add_complete(0, tool_delta(0, "call_1", "list_items", "{}"))
        assert accumulator.build() == ([ToolCall(id="call_1", name="list_items", arguments={})], [])


# =============================================================================
# ChatOrchestrator Tests
# =============================================================================


class TestChatOrchestrator:
    """Tests for ChatOrchestrator class."""

    @pytest.fixture
    def mock_client(self) -> MagicMock:
        """Create a mock HomeboxClient."""
        client = MagicMock()
        client.list_locations = AsyncMock(return_value=[{"id": "loc1", "name": "Test"}])
        client.list_tags = AsyncMock(return_value=[])
        client.list_items = AsyncMock(return_value={"items": [], "page": 1, "pageSize": 50, "total": 0})
        return client

    @pytest.fixture
    def session(self) -> ChatSession:
        """Create a fresh chat session."""
        return ChatSession()

    @pytest.fixture
    def executor(self, mock_client: MagicMock) -> ChatTools:
        """Create a ChatTools with mocked client."""
        return chat_tools(mock_client)

    @pytest.fixture
    def orchestrator(self, session: ChatSession, executor: ChatTools) -> ChatOrchestrator:
        """Create orchestrator with mocked dependencies."""
        return ChatOrchestrator(session=session, executor=executor)

    @staticmethod
    async def _text_events(orchestrator, prompt, *parts):
        async def stream():
            for content in parts:
                delta = SimpleNamespace(content=content, tool_calls=None)
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, message=None)], usage=None)
            usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            yield SimpleNamespace(choices=[], usage=usage)

        with patch("homebox_companion.chat.llm_client.get_router") as router:
            router.return_value.acompletion = AsyncMock(return_value=stream())
            return [event async for event in orchestrator.process_message(prompt)]

    @pytest.mark.asyncio
    async def test_process_message_adds_user_message(self, orchestrator: ChatOrchestrator, session: ChatSession):
        events = await self._text_events(orchestrator, "Hi", "Hello!")
        assert all(event.type != ChatEventType.ERROR for event in events)
        assert events[-1].type == ChatEventType.DONE
        assert [(msg.role, msg.content) for msg in session.messages] == [("user", "Hi"), ("assistant", "Hello!")]

    @pytest.mark.asyncio
    async def test_process_message_yields_text_event(self, orchestrator: ChatOrchestrator):
        events = await self._text_events(orchestrator, "Help me", "I can help ", "with that!")
        assert [e.data["content"] for e in events if e.type == ChatEventType.TEXT] == ["I can help ", "with that!"]

    @pytest.mark.asyncio
    async def test_process_message_yields_done_event(self, orchestrator: ChatOrchestrator):
        events = await self._text_events(orchestrator, "Test", "Done")
        assert events[-1].type == ChatEventType.DONE
        assert sum(e.type == ChatEventType.DONE for e in events) == 1

    @pytest.mark.asyncio
    async def test_process_message_yields_error_on_exception(self, orchestrator: ChatOrchestrator):
        """process_message should yield error event on LLM failure."""
        # Mock the Router to raise an error
        mock_router = MagicMock()
        private_error = "provider-private-error-sentinel"
        mock_router.acompletion = AsyncMock(side_effect=Exception(private_error))

        with patch(
            "homebox_companion.chat.llm_client.get_router",
            return_value=mock_router,
        ):
            events = []
            async for event in orchestrator.process_message("Test"):
                events.append(event)

        error_events = [e for e in events if e.type == ChatEventType.ERROR]
        assert len(error_events) == 1
        assert private_error not in error_events[0].data["message"]
        assert "provider stream failed" in error_events[0].data["message"]

    @pytest.mark.asyncio
    async def test_process_message_handles_chained_tool_calls(self, mock_client: MagicMock, session: ChatSession):
        """Orchestrator should handle multiple sequential tool calls correctly.

        This tests the exact scenario that triggered the original bug:
        1. User asks a question
        2. LLM makes a list_items call
        3. LLM receives results and makes a get_item call
        4. LLM provides final response

        The key assertion is that the session message sequence is valid:
        each tool message must be preceded by an assistant message with tool_calls.
        """
        executor = chat_tools(mock_client)
        orchestrator = ChatOrchestrator(session=session, executor=executor)

        mock_client.get_item_path = AsyncMock(return_value=[])
        # list_items is served by the client's list_items query
        mock_client.list_items = AsyncMock(
            return_value={
                "items": [{"id": "item-123", "name": "Picture Hanging Wire"}],
                "page": 1,
                "pageSize": 50,
                "total": 1,
            }
        )
        # Mock get_item tool
        mock_client.get_item = AsyncMock(
            return_value={
                "id": "item-123",
                "name": "Picture Hanging Wire",
                "description": "Steel wire for hanging pictures",
            }
        )

        async def create_streaming_tool_response(tool_name: str, tool_args: dict, call_id: str):
            """Create a streaming response with a tool call."""
            # First chunk: tool call start
            chunk1 = MagicMock()
            chunk1.choices = [MagicMock()]
            chunk1.choices[0].delta.content = None
            chunk1.choices[0].delta.tool_calls = [MagicMock()]
            chunk1.choices[0].delta.tool_calls[0].index = 0
            chunk1.choices[0].delta.tool_calls[0].id = call_id
            chunk1.choices[0].delta.tool_calls[0].function = MagicMock()
            chunk1.choices[0].delta.tool_calls[0].function.name = tool_name
            chunk1.choices[0].delta.tool_calls[0].function.arguments = ""
            chunk1.choices[0].message = None
            chunk1.usage = None
            yield chunk1

            # Second chunk: tool call arguments
            chunk2 = MagicMock()
            chunk2.choices = [MagicMock()]
            chunk2.choices[0].delta.content = None
            chunk2.choices[0].delta.tool_calls = [MagicMock()]
            chunk2.choices[0].delta.tool_calls[0].index = 0
            chunk2.choices[0].delta.tool_calls[0].id = None
            chunk2.choices[0].delta.tool_calls[0].function = MagicMock()
            chunk2.choices[0].delta.tool_calls[0].function.name = None
            chunk2.choices[0].delta.tool_calls[0].function.arguments = json.dumps(tool_args)
            chunk2.choices[0].message = None
            chunk2.usage = None
            yield chunk2

            # Final chunk
            chunk3 = MagicMock()
            chunk3.choices = [MagicMock()]
            chunk3.choices[0].delta.content = None
            chunk3.choices[0].delta.tool_calls = None
            chunk3.choices[0].message = None
            chunk3.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            yield chunk3

        async def create_streaming_text_response(text: str):
            """Create a streaming response with text content."""
            # Text chunk
            chunk1 = MagicMock()
            chunk1.choices = [MagicMock()]
            chunk1.choices[0].delta.content = text
            chunk1.choices[0].delta.tool_calls = None
            chunk1.choices[0].message = None
            chunk1.usage = None
            yield chunk1

            # Final chunk
            chunk2 = MagicMock()
            chunk2.choices = [MagicMock()]
            chunk2.choices[0].delta.content = None
            chunk2.choices[0].delta.tool_calls = None
            chunk2.choices[0].message = None
            chunk2.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            yield chunk2

        call_sequence = 0

        async def acompletion_side_effect(*args, **kwargs):
            nonlocal call_sequence
            call_sequence += 1
            if call_sequence == 1:
                return create_streaming_tool_response(
                    "list_items",
                    {"query": "wire"},
                    "call_list_items",
                )
            elif call_sequence == 2:
                return create_streaming_tool_response("get_item", {"item_id": "item-123"}, "call_get_item")
            else:
                return create_streaming_text_response("Based on my search, you have Picture Hanging Wire.")

        # Mock the Router with side_effect
        mock_router = MagicMock()
        mock_router.acompletion = AsyncMock(side_effect=acompletion_side_effect)

        with patch(
            "homebox_companion.chat.llm_client.get_router",
            return_value=mock_router,
        ):
            events = []
            async for event in orchestrator.process_message("What wire do I have?"):
                events.append(event)

        # Verify we got the expected events
        tool_start_events = [e for e in events if e.type == ChatEventType.TOOL_START]
        tool_result_events = [e for e in events if e.type == ChatEventType.TOOL_RESULT]
        text_events = [e for e in events if e.type == ChatEventType.TEXT]

        assert len(tool_start_events) == 2, f"Should have 2 tool start events, got {len(tool_start_events)}"
        assert len(tool_result_events) == 2, f"Should have 2 tool result events, got {len(tool_result_events)}"
        assert len(text_events) == 1, f"Should have 1 text event, got {len(text_events)}"

        # Both tools really ran and found the item
        for event in tool_result_events:
            assert event.data["result"]["success"] is True, event.data
            assert "item-123" in json.dumps(event.data["result"])
        mock_client.list_items.assert_awaited_once()
        mock_client.get_item.assert_awaited_once_with("token", "item-123")

        # Each follow-up LLM call received the previous tool result
        second_call_messages = mock_router.acompletion.await_args_list[1].kwargs["messages"]
        assert any(m["role"] == "tool" and "item-123" in m["content"] for m in second_call_messages)

        # Verify message sequence in session is valid
        # Each tool message must be preceded by an assistant message whose tool_calls
        # contains the matching tool_call_id
        messages = session.messages
        for i, msg in enumerate(messages):
            if msg.role == "tool":
                # Find the most recent assistant message with tool_calls containing this ID
                found_matching_assistant = False
                for j in range(i - 1, -1, -1):
                    prev_msg = messages[j]
                    if prev_msg.role == "assistant" and prev_msg.tool_calls:
                        assistant_call_ids = [tc.id for tc in prev_msg.tool_calls]
                        if msg.tool_call_id in assistant_call_ids:
                            found_matching_assistant = True
                            break

                assert found_matching_assistant, (
                    f"Tool message at index {i} with tool_call_id={msg.tool_call_id} "
                    f"has no preceding assistant message with matching tool_calls"
                )

    @pytest.mark.asyncio
    async def test_recursion_depth_limit(self, mock_client: MagicMock, session: ChatSession):
        """Orchestrator should stop after MAX_TOOL_RECURSION_DEPTH iterations."""
        executor = chat_tools(mock_client)
        orchestrator = ChatOrchestrator(session=session, executor=executor)

        # Mock a tool that always exists
        mock_client.list_locations = AsyncMock(return_value=[{"id": "loc1", "name": "Test"}])

        call_count = 0

        async def create_streaming_tool_response():
            """Create a streaming response that always calls list_locations."""
            nonlocal call_count
            call_count += 1

            # Simulate streaming chunks for a tool call
            # First chunk: tool call start
            chunk1 = MagicMock()
            chunk1.choices = [MagicMock()]
            chunk1.choices[0].delta.content = None
            chunk1.choices[0].delta.tool_calls = [MagicMock()]
            chunk1.choices[0].delta.tool_calls[0].index = 0
            chunk1.choices[0].delta.tool_calls[0].id = f"call_list_locations_{call_count}"
            chunk1.choices[0].delta.tool_calls[0].function = MagicMock()
            chunk1.choices[0].delta.tool_calls[0].function.name = "list_locations"
            chunk1.choices[0].delta.tool_calls[0].function.arguments = ""
            chunk1.choices[0].message = None
            chunk1.usage = None
            yield chunk1

            # Second chunk: tool call arguments
            chunk2 = MagicMock()
            chunk2.choices = [MagicMock()]
            chunk2.choices[0].delta.content = None
            chunk2.choices[0].delta.tool_calls = [MagicMock()]
            chunk2.choices[0].delta.tool_calls[0].index = 0
            chunk2.choices[0].delta.tool_calls[0].id = None
            chunk2.choices[0].delta.tool_calls[0].function = MagicMock()
            chunk2.choices[0].delta.tool_calls[0].function.name = None
            chunk2.choices[0].delta.tool_calls[0].function.arguments = "{}"
            chunk2.choices[0].message = None
            chunk2.usage = None
            yield chunk2

            # Final chunk
            chunk3 = MagicMock()
            chunk3.choices = [MagicMock()]
            chunk3.choices[0].delta.content = None
            chunk3.choices[0].delta.tool_calls = None
            chunk3.choices[0].message = None
            chunk3.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            yield chunk3

        # Create enough streaming responses to trigger the limit
        async def acompletion_side_effect(*args, **kwargs):
            return create_streaming_tool_response()

        # Mock the Router with side_effect
        mock_router = MagicMock()
        mock_router.acompletion = AsyncMock(side_effect=acompletion_side_effect)

        with patch(
            "homebox_companion.chat.llm_client.get_router",
            return_value=mock_router,
        ):
            events = []
            async for event in orchestrator.process_message("Test"):
                events.append(event)

        # When max recursion is hit, the orchestrator lets the LLM generate
        # a recovery explanation (as text), not an error event.
        # The mocked LLM will return another tool call attempt, but since
        # we're at max depth, it will call the LLM again without tools.
        # Check that we got a done event (indicating the flow completed)
        # and that the limit stopped the infinite loop
        done_events = [e for e in events if e.type == ChatEventType.DONE]
        assert len(done_events) == 1, "Should have exactly one done event"

        # The tool call count should be limited by MAX_TOOL_RECURSION_DEPTH
        from homebox_companion.chat.orchestrator import MAX_TOOL_RECURSION_DEPTH

        # The first response, one continuation per allowed depth, then one tool-free call for
        # the explanation. The mock keeps returning tool calls even then, which must stop.
        assert call_count == MAX_TOOL_RECURSION_DEPTH + 2, (
            f"Should have called LLM {MAX_TOOL_RECURSION_DEPTH + 2} times, got {call_count}"
        )
        assert any(e.type == ChatEventType.ERROR and "Tool limit reached" in e.data["message"] for e in events)
