"""Concurrency contracts for approval execution and chat session operations."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from homebox_companion.chat.approvals import ApprovalService
from homebox_companion.chat.orchestrator import ChatOrchestrator
from homebox_companion.chat.session import ChatSession, PendingApproval
from homebox_companion.chat.stream import ChatEventType
from homebox_companion.chat.types import ChatMessage, ToolCall
from homebox_companion.core.config import Settings
from homebox_companion.core.exceptions import HomeboxAuthError
from homebox_companion.mcp.executor import ToolExecutor
from homebox_companion.mcp.types import ToolResult
from server.api.chat import _claim_session, _SessionEventSourceResponse, approve_action, clear_history


def _pending_session() -> ChatSession:
    session = ChatSession()
    session.add_message(ChatMessage(role="tool", content='{"status":"awaiting_approval"}', tool_call_id="call-1"))
    session.add_pending_approval(
        PendingApproval(id="approval-1", tool_name="create_tag", parameters={"name": "Fragile"}, tool_call_id="call-1")
    )
    return session


@pytest.mark.asyncio
async def test_approval_is_claimed_before_write_and_cannot_execute_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _pending_session()
    executor = ToolExecutor()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def execute(_name: str, _params: dict[str, object], _token: str) -> ToolResult:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return ToolResult(success=True, data={"id": "tag-1"})

    monkeypatch.setattr(executor, "execute", execute)
    service = ApprovalService(session, executor)
    first = asyncio.create_task(service.execute("approval-1", "token"))
    await started.wait()
    assert session.list_pending_approvals() == []
    with pytest.raises(ValueError, match="not found or expired"):
        await service.execute("approval-1", "token")
    assert not service.reject("approval-1", "too late")
    release.set()
    result, _ = await first
    assert result.success and calls == 1
    assert json.loads(session.messages[0].content)["success"] is True


@pytest.mark.asyncio
async def test_cancelled_write_keeps_approval_consumed_and_marks_outcome_uncertain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _pending_session()
    executor = ToolExecutor()
    started = asyncio.Event()

    async def execute(_name: str, _params: dict[str, object], _token: str) -> ToolResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(executor, "execute", execute)
    service = ApprovalService(session, executor)
    task = asyncio.create_task(service.execute("approval-1", "token"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.list_pending_approvals() == []
    assert "result is unknown" in json.loads(session.messages[0].content)["error"]
    with pytest.raises(ValueError, match="not found or expired"):
        await service.execute("approval-1", "token")


def test_busy_session_rejects_overlapping_operations() -> None:
    session = _pending_session()
    _claim_session(session, "message")
    for operation in ("message", "approve", "reject", "clear"):
        with pytest.raises(HTTPException) as exc:
            _claim_session(session, operation)
        assert exc.value.status_code == 409
    session.end_operation("message")
    _claim_session(session, "approve")
    session.end_operation("approve")


@pytest.mark.asyncio
async def test_cancelled_response_releases_claim_before_stream_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    started = asyncio.Event()

    async def response_call(*_args: Any, **_kwargs: Any) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(EventSourceResponse, "__call__", response_call)
    _claim_session(session, "message")

    async def events():
        yield {"data": "unused"}

    response = _SessionEventSourceResponse(content=events())
    response.session = session
    task = asyncio.create_task(response(cast(Any, {}), cast(Any, None), cast(Any, None)))
    await started.wait()
    with pytest.raises(HTTPException) as exc:
        _claim_session(session, "clear")
    assert exc.value.status_code == 409
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _claim_session(session, "clear")
    session.end_operation("clear")


@pytest.mark.asyncio
async def test_orchestrator_uses_injected_chat_setting() -> None:
    session = ChatSession()
    orchestrator = ChatOrchestrator(
        session=session,
        executor=ToolExecutor(),
        app_settings=Settings(_env_file=None, chat_enabled=False),
    )
    events = [event async for event in orchestrator.process_message("hello", "token")]
    assert len(events) == 1 and events[0].type == ChatEventType.ERROR
    assert session.messages == []


@pytest.mark.asyncio
async def test_cancelled_read_stream_keeps_matching_tool_result(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    executor = ToolExecutor()
    monkeypatch.setattr(executor, "get_tool", lambda _name: SimpleNamespace(Params=lambda **_: None))
    monkeypatch.setattr(executor, "requires_approval", lambda _name: False)
    orchestrator = ChatOrchestrator(session=session, executor=executor)
    stream = orchestrator._handle_tool_calls("", [ToolCall(id="call-1", name="read_tool", arguments={})], "", [])

    assert (await anext(stream)).type == ChatEventType.TOOL_START
    await stream.aclose()

    history = session.get_history()
    assert len(history) == 2
    assert history[0]["tool_calls"][0]["id"] == history[1]["tool_call_id"]
    assert "interrupted" in json.loads(history[1]["content"])["error"]


@pytest.mark.asyncio
async def test_display_info_failure_keeps_matching_tool_result(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    executor = ToolExecutor()
    monkeypatch.setattr(executor, "get_tool", lambda _name: SimpleNamespace(Params=lambda **_: None))
    monkeypatch.setattr(executor, "requires_approval", lambda _name: True)

    async def fail_display_info(_name: str, _params: dict[str, object], _token: str) -> None:
        raise RuntimeError("display lookup failed")

    monkeypatch.setattr(executor, "get_display_info", fail_display_info)
    orchestrator = ChatOrchestrator(session=session, executor=executor)
    stream = orchestrator._handle_tool_calls("", [ToolCall(id="call-1", name="write_tool", arguments={})], "", [])

    with pytest.raises(RuntimeError, match="display lookup failed"):
        _ = [event async for event in stream]

    history = session.get_history()
    assert len(history) == 2
    assert history[0]["tool_calls"][0]["id"] == history[1]["tool_call_id"]
    assert "interrupted" in json.loads(history[1]["content"])["error"]
    assert session.pending_approvals == {}


@pytest.mark.asyncio
async def test_invalid_write_is_returned_to_model_instead_of_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    orchestrator = ChatOrchestrator(session=session, executor=ToolExecutor())
    continued: list[int] = []

    async def continue_with_results(_token: str, _tools: object, depth: int):
        continued.append(depth)
        return
        yield

    monkeypatch.setattr(orchestrator, "_continue_with_results", continue_with_results)
    call = ToolCall(id="call-1", name="update_item", arguments={"item_id": "i", "parent_id": "p", "location_id": "l"})

    _ = [event async for event in orchestrator._handle_tool_calls("", [call], "", [])]

    assert session.pending_approvals == {}
    assert "Pass only one of parent_id, location_id or clear_parent" in session.get_history()[1]["content"]
    assert continued == [1]


@pytest.mark.asyncio
async def test_clear_rejects_busy_session_then_resets_same_session() -> None:
    app = FastAPI()
    app.state.settings = Settings(_env_file=None, chat_enabled=True, demo_mode=False)
    request = Request({"type": "http", "app": app})
    session = _pending_session()
    old_id = session.session_id
    _claim_session(session, "approve")
    with pytest.raises(HTTPException) as exc:
        await clear_history(request, session)
    assert exc.value.status_code == 409
    assert session.pending_approvals
    session.end_operation("approve")
    result = await clear_history(request, session)
    assert result.success
    assert session.session_id != old_id
    assert session.messages == [] and session.pending_approvals == {}


def _chat_request() -> Request:
    app = FastAPI()
    app.state.settings = Settings(_env_file=None, chat_enabled=True, demo_mode=False)
    return Request({"type": "http", "app": app})


@pytest.mark.asyncio
async def test_invalid_approval_edit_leaves_approval_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    session.add_pending_approval(
        PendingApproval(id="approval-1", tool_name="update_item", parameters={"item_id": "i", "location_id": "l"})
    )
    executor = ToolExecutor()

    async def execute(*_args: object) -> ToolResult:
        raise AssertionError("invalid edits must not execute")

    monkeypatch.setattr(executor, "execute", execute)

    result, _ = await ApprovalService(session, executor).execute("approval-1", "", modified_params={"parent_id": "p"})

    assert result.success is False
    assert "Pass only one of parent_id, location_id or clear_parent" in (result.error or "")
    assert "approval-1" in session.pending_approvals


@pytest.mark.asyncio
async def test_approval_domain_errors_reach_the_central_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _pending_session()
    executor = ToolExecutor()

    async def execute(*_args: object) -> ToolResult:
        raise HomeboxAuthError("token expired upstream")

    monkeypatch.setattr(executor, "execute", execute)

    # Re-raised so the app handler returns 401 AUTH_FAILED and the frontend can re-authenticate.
    with pytest.raises(HomeboxAuthError):
        await approve_action("approval-1", _chat_request(), session, executor)
    assert session.pending_approvals == {}


@pytest.mark.asyncio
async def test_unexpected_approval_error_hides_its_details(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _pending_session()
    executor = ToolExecutor()

    async def execute(*_args: object) -> ToolResult:
        raise RuntimeError("upstream body with secret-token")

    monkeypatch.setattr(executor, "execute", execute)

    response = await approve_action("approval-1", _chat_request(), session, executor)

    assert response.status_code == 500
    assert b"secret-token" not in response.body
    assert "interrupted" in json.loads(session.get_history()[0]["content"])["error"]


@pytest.mark.asyncio
async def test_long_purchase_price_scan_has_own_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Scale the timings down while reproducing 1,000 detail reads in batches
    # that exceed the ordinary read deadline.
    from homebox_companion.chat import orchestrator as orchestration

    monkeypatch.setattr(orchestration, "TOOL_EXECUTION_TIMEOUT", 0.05)
    monkeypatch.setattr(orchestration, "TOOL_EXECUTION_TIMEOUT_OVERRIDES", {"get_inventory_statistics": 4.0})
    client = MagicMock()
    client.list_tags = AsyncMock(return_value=[{"id": "records", "name": "Records"}])
    entries = [{"id": str(i), "name": f"Record {i}"} for i in range(1000)]

    async def list_items(_token, *, tag_ids, page, page_size):
        assert tag_ids == ["records"]
        return {"items": entries[(page - 1) * page_size : page * page_size], "total": len(entries)}

    async def get_item(_token, item_id):
        await asyncio.sleep(0.002)
        return {**entries[int(item_id)], "purchasePrice": 0 if int(item_id) < 400 else 100}

    async def stuck(_token):
        await asyncio.Event().wait()

    client.list_items = AsyncMock(side_effect=list_items)
    client.get_item = AsyncMock(side_effect=get_item)
    client.get_statistics = AsyncMock(side_effect=stuck)
    session = ChatSession()
    orchestrator = ChatOrchestrator(session=session, executor=ToolExecutor(client))
    calls = [
        ToolCall(id="regular", name="get_statistics", arguments={}),
        ToolCall(id="scan", name="get_inventory_statistics", arguments={"tag_name": "Records", "unpriced_limit": 0}),
    ]
    events = [event async for event in orchestrator._execute_tools_parallel(calls, "token")]
    results = [event.data["result"] for event in events if event.type == ChatEventType.TOOL_RESULT]
    assert len(results) == 2
    assert not results[0]["success"] and "timed out" in results[0]["error"]
    assert results[1]["success"]
    assert results[1]["data"]["total"] == 1000
    assert results[1]["data"]["without_purchase_price"] == 400
    assert results[1]["data"]["with_purchase_price"] == 600
    assert client.get_item.await_count == 1000
    assert [message.tool_call_id for message in session.messages] == ["regular", "scan"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "pagination", "timeout"])
async def test_chat_price_scan_of_overlapping_tags(monkeypatch: pytest.MonkeyPatch, failure: str | None) -> None:
    from homebox_companion.chat import orchestrator as orchestration
    from homebox_companion.chat.llm_client import LLMClient

    monkeypatch.setattr(orchestration, "TOOL_EXECUTION_TIMEOUT", 0.05)
    monkeypatch.setattr(
        orchestration,
        "TOOL_EXECUTION_TIMEOUT_OVERRIDES",
        {"get_inventory_statistics": 1.0 if failure == "timeout" else 5.0},
    )
    client = MagicMock()
    client.list_tags = AsyncMock(return_value=[{"id": "a", "name": "Records"}, {"id": "b", "name": "Collection"}])
    rows = [{"id": str(i), "name": f"Record {i}"} for i in range(1000)]
    tag_rows = {"a": rows[:700], "b": rows[300:]}

    async def list_items(_token, *, tag_ids, page, page_size):
        items = tag_rows[tag_ids[0]]
        if failure == "pagination" and tag_ids == ["b"] and page == 2:
            return {"items": [], "total": len(items)}
        return {"items": items[(page - 1) * page_size : page * page_size], "total": len(items)}

    async def get_item(_token, item_id):
        if failure == "timeout" and item_id == "700":
            await asyncio.Event().wait()
        await asyncio.sleep(0.002)
        return {**rows[int(item_id)], "purchasePrice": 0 if int(item_id) < 400 else 100}

    client.list_items = AsyncMock(side_effect=list_items)
    client.get_item = AsyncMock(side_effect=get_item)
    session = ChatSession()
    llm = LLMClient()
    continuation_results = []

    async def complete_stream(messages, _tools):
        if not any(message["role"] == "tool" for message in messages):
            tool_call = SimpleNamespace(
                index=0,
                id="price-scan",
                function=SimpleNamespace(
                    name="get_inventory_statistics",
                    arguments=json.dumps({"tag_names": ["Records", "Collection"], "unpriced_limit": 0}),
                ),
            )
            delta = SimpleNamespace(content=None, tool_calls=[tool_call])
        else:
            tool_result = json.loads(next(message["content"] for message in messages if message["role"] == "tool"))
            continuation_results.append(tool_result)
            if tool_result["success"]:
                content = f"Unique items: {tool_result['data']['unique_total']}"
            else:
                content = "The scan did not complete; exact totals are unavailable."
            delta = SimpleNamespace(content=content, tool_calls=None)
        yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, message=None)], usage=None)

    monkeypatch.setattr(llm, "complete_stream", complete_stream)
    orchestrator = ChatOrchestrator(session=session, executor=ToolExecutor(client), llm=llm)
    events = [
        event async for event in orchestrator.process_message("Compare prices in Records and Collection", "token")
    ]
    results = [event.data["result"] for event in events if event.type == ChatEventType.TOOL_RESULT]
    assert len(results) == 1 and results == continuation_results
    assert events[-1].type == ChatEventType.DONE
    fetched_ids = [call.args[1] for call in client.get_item.await_args_list]
    assert len(fetched_ids) == len(set(fetched_ids))
    if failure:
        assert not results[0]["success"]
        assert "data" not in results[0]
        expected_error = "incomplete" if failure == "pagination" else "timed out"
        assert expected_error in results[0]["error"]
        assert session.messages[-1].content == "The scan did not complete; exact totals are unavailable."
    else:
        data = results[0]["data"]
        assert len(fetched_ids) == 1000
        assert [tag["total"] for tag in data["tags"]] == [700, 700]
        assert [tag["without_purchase_price"] for tag in data["tags"]] == [400, 100]
        assert data["unique_total"] == 1000
        assert data["unique_without_purchase_price"] == 400
        assert data["unique_with_purchase_price"] == 600
        assert session.messages[-1].content == "Unique items: 1000"


@pytest.mark.asyncio
async def test_edited_price_reaches_followup_as_user_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ChatSession()
    session.add_message(ChatMessage(role="tool", content='{"status":"awaiting_approval"}', tool_call_id="call-1"))
    session.add_pending_approval(
        PendingApproval(
            id="approval-1",
            tool_name="update_item",
            parameters={"item_id": "i", "purchase_price": 18.75},
            tool_call_id="call-1",
        )
    )
    executor = ToolExecutor()
    monkeypatch.setattr(
        executor, "execute", AsyncMock(return_value=ToolResult(success=True, data={"purchasePrice": 18.94}))
    )
    await ApprovalService(session, executor).execute(
        "approval-1", "", modified_params={"item_id": "i", "purchase_price": 18.95}
    )
    history = json.loads(session.messages[-1].content or "{}")
    assert history["user_edited_fields"] == ["purchase_price"]
    assert history["data"]["purchasePrice"] == 18.94


@pytest.mark.asyncio
async def test_approval_logs_omit_private_edit_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from loguru import logger

    session = _pending_session()
    executor = ToolExecutor()
    monkeypatch.setattr(executor, "execute", AsyncMock(return_value=ToolResult(success=True)))
    records: list[str] = []
    sink = logger.add(lambda event: records.append(str(event)), level="INFO")
    try:
        service = ApprovalService(session, executor)
        await service.execute("approval-1", "", modified_params={"name": "private-edit"})
    finally:
        logger.remove(sink)
    assert "create_tag" in "".join(records)
    assert "private-edit" not in "".join(records)
