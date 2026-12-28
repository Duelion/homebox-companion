"""Contracts for the replacement chat adapter and shared writer."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from homebox_companion.chat.approvals import ApprovalService
from homebox_companion.chat.session import ChatSession, PendingApproval
from homebox_companion.chat.tools import CHAT, ChatTools
from homebox_companion.chat.types import ChatMessage, ToolCall
from homebox_companion.inventory.dispatch import Permission, QueryError
from homebox_companion.inventory.mutations import collection_lock, dispatch_write
from homebox_companion.inventory.receipts import RETENTION, Conflict, Receipts, StoreUnavailable


@pytest.fixture
def tools(tmp_path):
    g = MagicMock()
    g.access = SimpleNamespace(identity_scope="user", group_id="group")
    g.base_url = "http://example.test"
    g.get_item = AsyncMock(return_value={"id": "i", "entityType": {"isLocation": False}, "quantity": 1, "name": "Tool"})
    g.get_item_path = AsyncMock(return_value=[])
    g.list_items = AsyncMock(return_value={"items": [], "total": 0})
    g.create_tag = AsyncMock(return_value={"id": "tag"})
    g.delete_item = AsyncMock()
    g.list_maintenance = AsyncMock(return_value=[])
    g.update_item = AsyncMock()
    receipts = Receipts(tmp_path / "test.db")
    yield ChatTools(g, ChatSession(), receipts)
    receipts.close()


@pytest.mark.parametrize("writes", [False, True])
def test_schemas_are_native_and_filtered(tools, writes):
    schemas = {s["function"]["name"]: s["function"] for s in tools.get_tool_schemas(include_write=writes)}
    assert set(schemas) == {op.name for op in CHAT.values() if writes or op.permission is Permission.READ}
    assert not {"delete_attachment", "upload_attachment", "get_attachment", "search_items"} & schemas.keys()
    assert ("ensure_asset_ids" in schemas) == writes
    assert "expected_revision" not in json.dumps(schemas)
    assert "idempotency_key" not in json.dumps(schemas)
    for name, schema in schemas.items():
        assert schema["description"]
        assert tools.get_tool(name) and schema["parameters"]["type"] == "object"
        assert tools.requires_approval(name) == (CHAT[name].permission is not Permission.READ)


async def propose(tools, name, args):
    display, baseline = await tools.preview(name, args)
    approval = PendingApproval(
        id="request",
        tool_name=name,
        parameters=args,
        display_info=display,
        baseline=baseline,
        identity_scope="user",
        group_id="group",
    )
    tools.session.add_pending_approval(approval)
    return approval


@pytest.mark.asyncio
async def test_generic_preview_has_no_mutation_or_edit_fields(tools):
    approval = await propose(tools, "ensure_asset_ids", {})
    assert approval.display_info.generic and not approval.display_info.editable_fields
    assert not (await tools.execute("create_tag", {"name": "X"})).success
    service = ApprovalService(tools.session, tools)
    result, _ = await service.execute("request", {"unknown": True})
    assert not result.success
    assert tools.session.get_pending_approval("request")
    assert tools.session.reject_approval("request", "Declined")
    assert not tools.receipts.path.exists()
    tools.gateway.create_tag.assert_not_called()


@pytest.mark.asyncio
async def test_deletion_needs_confirmation_even_if_rendered_as_ordinary_card(tools):
    tools.gateway.list_items.return_value = {"items": [{"id": "i"}], "total": 1}
    approval = await propose(tools, "delete_item", {"item_id": "i"})
    assert approval.baseline
    approval.display_info.destructive = False
    service = ApprovalService(tools.session, tools)
    for edit in (None, {"item_id": "another"}):
        result, _ = await service.execute("request", edit)
        assert not result.success and not tools.receipts.path.exists()
    result, _ = await service.execute("request", confirm_delete=True)
    assert result.success and tools.session.outcomes["request"]["approval_state"] == "consumed"
    tools.gateway.delete_item.assert_awaited_once_with("i")
    with pytest.raises(ValueError):
        await service.execute("request", confirm_delete=True)


@pytest.mark.asyncio
async def test_stale_at_preview_or_commit(tools):
    args = {"item_id": "i", "quantity": 2}
    tools.session.observations["i"] = {"quantity": 0}
    with pytest.raises(QueryError):
        await propose(tools, "update_item", args)
    assert not tools.receipts.path.exists()
    with pytest.raises(QueryError):
        await propose(tools, "update_item", args)
    assert (await tools.execute("get_item", {"item_id": "i"})).success
    await propose(tools, "update_item", args)
    tools.gateway.get_item.return_value["quantity"] = 5
    result, _ = await ApprovalService(tools.session, tools).execute("request")
    assert not result.success and result.data["status"] == "rejected"
    tools.gateway.update_item.assert_not_called()


def test_history_keeps_uncertain_receipts_and_drops_transient_fields(tools):
    session = tools.session
    session.outcomes["test"] = {"tool": "create_item", "data": {"status": "outcome_unknown", "id": "known-id"}}
    session.add_message(
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="1", name="create_item", arguments={"notes": "sentinel", "serial_number": "sentinel"})
            ],
        )
    )
    session.add_message(
        ChatMessage(role="tool", content=json.dumps({"item": {"serialNumber": "sentinel"}}), tool_call_id="1")
    )
    for role in ("user", "assistant"):
        session.add_message(ChatMessage(role=role, content="Repeated sentinel"))
    session.add_message(
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="q", name="list_items", arguments={"query": "sentinel"})],
        )
    )
    session.add_message(ChatMessage(role="tool", content='{"filters":{"query":"sentinel"}}', tool_call_id="q"))
    session.scrub_tool_history()
    assert "sentinel" not in json.dumps(session.get_history())
    for _ in range(30):
        session.add_message(ChatMessage(role="user", content="continue"))
    assert "known-id" in session.outcome_context() and "outcome_unknown" in session.outcome_context()


async def write(tools, key, name="Workshop", scope="external-writer"):
    return await dispatch_write(CHAT, "create_tag", {"name": name}, tools.gateway, tools.receipts, key, scope)


@pytest.mark.asyncio
async def test_race_restart_scope_and_retention(tools):
    key = uuid4()
    async with collection_lock(tools.gateway):
        task = asyncio.create_task(write(tools, key))
        await asyncio.sleep(0)
        assert (await write(tools, key)).status == "in_progress"
        tools.gateway.create_tag.assert_not_called()
    result = await task
    assert result.id == "tag"
    tools.receipts.close()
    assert await write(tools, key) == result
    for field in ("group_id", "identity_scope"):
        old = getattr(tools.gateway.access, field)
        setattr(tools.gateway.access, field, "different")
        with pytest.raises(Conflict):
            await write(tools, key)
        setattr(tools.gateway.access, field, old)
    with pytest.raises(Conflict):
        await write(tools, key, "changed")
    with pytest.raises(Conflict):
        await write(tools, key, scope="session")
    tools.gateway.create_tag.assert_awaited_once()
    with tools.receipts.db as db:
        db.execute("UPDATE receipts SET finished=finished-?", (RETENTION + 1,))
    await write(tools, key)
    assert tools.gateway.create_tag.await_count == 2


@pytest.mark.asyncio
async def test_storage_outage_and_restart(tmp_path, tools, monkeypatch):
    key = uuid4()
    tools.receipts.path = tmp_path
    with pytest.raises(StoreUnavailable):
        await write(tools, key)
    tools.gateway.create_tag.assert_not_called()
    tools.receipts.path = tmp_path / "journal.db"
    finish = tools.receipts.finish

    def disk_full(*args):
        tools.receipts.close()
        raise StoreUnavailable("offline")

    monkeypatch.setattr(tools.receipts, "finish", disk_full)
    result = await write(tools, key)
    assert result.status == "outcome_unknown" and result.id == "tag"
    monkeypatch.setattr(tools.receipts, "finish", finish)
    assert await write(tools, key) == result
    with sqlite3.connect(tools.receipts.path) as db:
        row = db.execute("SELECT state,finished,facts FROM receipts").fetchone()
        assert row[0] == "outcome_unknown" and row[1] is None and "Workshop" not in row[2]
        db.execute("UPDATE receipts SET version=999")
    with pytest.raises(Conflict):
        await write(tools, key)
    tools.gateway.create_tag.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_after_dispatch_is_not_retried(tools):
    started = asyncio.Event()

    async def slow(**kwargs):
        started.set()
        await asyncio.Event().wait()

    tools.gateway.create_tag.side_effect = slow
    key = uuid4()
    task = asyncio.create_task(write(tools, key))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await write(tools, key)).status == "outcome_unknown"
    tools.gateway.create_tag.assert_awaited_once()


@pytest.mark.asyncio
async def test_reciprocal_moves_and_concurrent_tag_addition(tools):
    from typing import Any

    records: dict[str, dict[str, Any]] = {
        name: {
            "name": name,
            "id": name,
            "quantity": 1,
            "tags": [],
            "entityType": {"isLocation": False},
            "assetId": "012-345",
            "fields": [{"id": "field", "type": "text", "name": "Material", "textValue": "Steel"}],
        }
        for name in ("a", "b")
    }

    async def read(key):
        await asyncio.sleep(0)
        return dict(records[key])

    async def update(key, payload):
        await asyncio.sleep(0)
        row = records[key]
        parent = payload.get("parentId")
        row.update(payload, parent={"id": parent} if parent else None, tags=[{"id": x} for x in payload["tagIds"]])
        return dict(row)

    tools.gateway.get_item.side_effect = read
    tools.gateway.update_item.side_effect = update
    tools.gateway.list_tags = AsyncMock(return_value=[{"id": "one"}, {"id": "two"}])

    async def change(target, **kwargs):
        return await dispatch_write(
            CHAT,
            "update_item",
            {"item_id": target, **kwargs},
            tools.gateway,
            tools.receipts,
            uuid4(),
            "external-writer",
        )

    moved = await asyncio.gather(change("a", parent_id="b"), change("b", parent_id="a"))
    assert sorted(x.status for x in moved) == ["completed", "rejected"]
    tagged = await asyncio.gather(change("a", add_tag_ids=["one"]), change("a", add_tag_ids=["two"]))
    assert all(x.status == "completed" for x in tagged)
    assert set(records["a"]["tagIds"]) == {"one", "two"}
    assert records["a"]["assetId"] == "012-345" and records["a"]["fields"][0]["textValue"] == "Steel"
    assert (await change("a", replace_tag_ids=[])).tag_ids == []


@pytest.mark.asyncio
async def test_known_item_checkpoint_and_offline_resolution(tools, monkeypatch, capsys):
    import sys

    from homebox_companion.inventory.receipts import main

    key = uuid4()
    tools.gateway.create_item = AsyncMock(return_value={"id": "i"})
    tools.gateway.get_item.side_effect = [
        {"id": "loc", "entityType": {"isLocation": True}},
        tools.gateway.get_item.return_value,
    ]
    tools.gateway.update_item.side_effect = TimeoutError()

    async def run():
        return await dispatch_write(
            CHAT,
            "create_item",
            {"name": "private-name", "manufacturer": "private", "location_id": "loc"},
            tools.gateway,
            tools.receipts,
            key,
            "external-writer",
        )

    result = await run()
    assert result.status == "outcome_unknown" and result.id == "i"
    tools.receipts.close()
    monkeypatch.setattr(
        sys,
        "argv",
        ["receipts", "--db", str(tools.receipts.path), "--key", str(key), "--verified", "--resolve", "partial"],
    )
    main()
    report = capsys.readouterr().out
    assert "private" not in report and "partial" in report
    resolved = await run()
    assert resolved.id == "i" and resolved.status == "partial"
    tools.gateway.create_item.assert_awaited_once()
    tools.gateway.update_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_sibling_read_cannot_rebase_a_stale_quantity(tools):
    from homebox_companion.chat.orchestrator import ChatOrchestrator

    tools.gateway.get_item.return_value["quantity"] = 5.5
    assert (await tools.execute("get_item", {"item_id": "i"})).data["item"]["quantity"] == 5.5
    tools.gateway.get_item.return_value["quantity"] = 8
    chat = ChatOrchestrator(tools.session, tools)
    calls = [
        ToolCall(id="r", name="get_item", arguments={"item_id": "i"}),
        ToolCall(id="w", name="update_item", arguments={"item_id": "i", "quantity": 4}),
    ]
    async for _ in chat._handle_tool_calls("", calls, []):
        pass
    assert not tools.session.pending_approvals
    assert "changed since the last read" in tools.session.messages[-1].content
    tools.gateway.update_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_tag_clear_proposal_omits_null_add(tools):
    from homebox_companion.chat.orchestrator import ChatOrchestrator

    chat = ChatOrchestrator(tools.session, tools)
    args = {"item_id": "i", "add_tag_ids": None, "replace_tag_ids": []}
    async for _ in chat._handle_tool_calls("", [ToolCall(id="w", name="update_item", arguments=args)], []):
        pass
    [pending] = tools.session.list_pending_approvals()
    assert pending.parameters == {"item_id": "i", "replace_tag_ids": []}
    assert "add_tag_ids" not in pending.display_info.editable_fields


@pytest.mark.asyncio
async def test_interrupted_creation_keeps_checkpoint_for_status_and_history(tools):
    from server.api.chat import approval_status

    session = tools.session
    tools.gateway.get_location = AsyncMock(return_value={"name": "Office"})
    tools.gateway.get_item.side_effect = lambda key: {
        "id": key,
        "entityType": {"isLocation": key == "room"},
        "quantity": 1,
        "name": "Desk",
    }
    tools.gateway.create_item = AsyncMock(return_value={"id": "created"})
    started = asyncio.Event()

    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()

    tools.gateway.update_item.side_effect = blocked
    approval = await propose(tools, "create_item", {"name": "Desk", "location_id": "room", "manufacturer": "A"})
    approval.tool_call_id = "w"
    session.add_message(ChatMessage(role="tool", content='{"status":"awaiting_approval"}', tool_call_id="w"))
    from fastapi import Request

    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(chat_enabled=True, demo_mode=False)))
    request = Request({"type": "http", "app": app})
    session.begin_operation("approve")
    task = asyncio.create_task(ApprovalService(session, tools).execute("request"))
    await asyncio.wait_for(started.wait(), 3)
    assert (await approval_status("request", request, session, tools))["data"]["status"] == "in_progress"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    session.end_operation("approve")
    result = await approval_status("request", request, session, tools)
    assert result["data"]["status"] == "outcome_unknown"
    assert result["data"]["id"] == "created"
    assert str(approval.write_key) not in json.dumps(result)
    assert "created" in session.messages[-1].content
    assert "created" in session.outcome_context()
    tools.gateway.create_item.assert_awaited_once()
    session.clear()
    assert not session.receipt_refs


@pytest.mark.asyncio
async def test_edited_name_is_confirmed_without_journaling_prose(tools):
    from homebox_companion.chat.stream import StreamEmitter

    tools.gateway.create_tag.return_value = {"id": "t", "name": "Edited by Homebox"}
    approval = await propose(tools, "create_tag", {"name": "Proposed"})
    approval.tool_call_id = "w"
    tools.session.add_message(ChatMessage(role="tool", content="{}", tool_call_id="w"))
    result, _ = await ApprovalService(tools.session, tools).execute("request", {"name": "Edited"})
    assert result.success
    text = StreamEmitter.confirmation_message(
        tool_name="create_tag", success=True, data=result.data, display_info=approval.display_info
    )
    assert "Edited by Homebox" in text and "Proposed" not in text
    assert "Edited" in tools.session.messages[-1].content
    assert "Edited" not in tools.session.outcome_context()
    assert b"Edited" not in tools.receipts.path.read_bytes()


@pytest.mark.asyncio
async def test_invalid_create_edit_stays_pending_and_expiry_closes_history(tools):
    from datetime import UTC, datetime, timedelta

    tools.gateway.get_location = AsyncMock(return_value={"name": "Office"})
    approval = await propose(tools, "create_item", {"name": "Desk", "location_id": "room"})
    approval.tool_call_id = "w"
    tools.session.add_message(ChatMessage(role="tool", content='{"status":"awaiting_approval"}', tool_call_id="w"))
    for changes in [{"name": "x" * 256}, {"description": "x" * 1001}]:
        result, _ = await ApprovalService(tools.session, tools).execute("request", changes)
        assert not result.success and tools.session.get_pending_approval("request")
        assert not tools.receipts.path.exists()
    approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert not tools.session.get_pending_approval("request")
    assert json.loads(tools.session.messages[-1].content)["rejected"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["item", "tag", "location"])
async def test_dependent_delete_remains_unresolved_with_bounded_evidence(tools, name):
    g = tools.gateway
    children = [{"id": f"child{n}"} for n in range(105)]
    g.get_item.return_value.update(
        children=children, attachments=[{"id": "file"}], entityType={"isLocation": name == "location"}
    )
    g.list_items.return_value = {"items": [], "total": 0}
    g.list_locations = AsyncMock(return_value=[])
    if name == "item":
        g.get_item.return_value["children"] = []
        g.list_items.return_value = {
            "items": [{"id": "i"}, *[{**c, "parent": {"id": "i"}} for c in children]],
            "total": 106,
        }
    if name == "location":
        g.list_items.return_value = {"items": [{"id": "other", "parent": {"id": "container"}}], "total": 1}
        g.get_item.side_effect = lambda key: (
            g.get_item.return_value if key == "i" else {"id": key, "parent": {"id": "container"}, "locationId": "i"}
        )
    g.get_tag = AsyncMock(return_value={"id": "i", "name": "Tools"})
    g.list_tags = AsyncMock(return_value=[{"id": "nested", "parentId": "i"}])
    if name == "tag":
        g.list_items.return_value = {"items": children[:100], "total": 105}
    op = "delete_" + name
    setattr(g, op, AsyncMock())
    key = uuid4()
    for _ in range(2):
        result = await dispatch_write(CHAT, op, {name + "_id": "i"}, g, tools.receipts, key, "external-writer")
        assert result.status == "outcome_unknown" and result.id == "i"
    getattr(g, op).assert_awaited_once()
    facts = json.loads(tools.receipts.db.execute("SELECT facts FROM receipts").fetchone()[0])
    field = "assignments" if name == "tag" else "children"
    assert facts[field + "_truncated"] and facts[field + "_count"] == 105 and len(facts[field]) == 100
    if name == "location":
        assert facts["overrides"] == ["other"]
    if name == "tag":
        assert facts["child_tags"] == ["nested"]


@pytest.mark.asyncio
async def test_incomplete_tag_detail_cannot_erase_fields(tools):
    tools.gateway.get_tag = AsyncMock(return_value={"id": "t", "name": "Sparse"})
    tools.gateway.update_tag = AsyncMock()
    result = await dispatch_write(
        CHAT, "update_tag", {"tag_id": "t", "name": "New"}, tools.gateway, tools.receipts, uuid4(), "external-writer"
    )
    assert result.status == "rejected"
    tools.gateway.update_tag.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["quantity", "purchasePrice", "tags"])
async def test_summary_evidence_must_still_match_before_proposal(tools, field):
    g = tools.gateway
    row = {"id": "i", "name": "Tool", "quantity": 5, "purchasePrice": 0, "tags": [{"id": "a", "name": "A"}]}
    g.list_locations = AsyncMock(return_value=[])
    g.list_items.return_value = {"items": [row], "total": 1}
    g.get_item.return_value.update(row)
    if field == "tags":
        result = await tools.execute("list_items", {})
        g.get_item.return_value["tags"] = [*row["tags"], {"id": "b", "name": "B"}]
        args = {"replace_tag_ids": []}
        _, baseline = await tools.preview("update_item", {"item_id": "i", "add_tag_ids": ["c"]})
        assert baseline is None
    else:
        result = await tools.execute("get_inventory_statistics", {"field": field, "list_limit": 5})
        g.get_item.return_value[field] = 8
        args = {"quantity": 4} if field == "quantity" else {"purchase_price": 3.5}
    assert result.success
    with pytest.raises(QueryError, match="changed"):
        await propose(tools, "update_item", {"item_id": "i", **args})
    assert not tools.session.pending_approvals and not tools.receipts.path.exists()
    g.update_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["outcome_unknown", "created_incomplete"])
async def test_continue_cannot_mint_another_approval_for_an_unresolved_create(tools, status, monkeypatch):
    from homebox_companion.chat.cards import ToolResult
    from homebox_companion.chat.orchestrator import ChatOrchestrator

    tools.gateway.get_location = AsyncMock(return_value={"name": "Office"})
    args = {"name": "Desk", "location_id": "room"}
    await propose(tools, "create_item", args)
    commit = AsyncMock(return_value=ToolResult(success=False, data={"id": "known", "status": status}))
    monkeypatch.setattr(tools, "commit", commit)
    await ApprovalService(tools.session, tools).execute("request")
    for n in range(30):
        tools.session.outcomes[str(n)] = {"tool": "update_item", "data": {"status": "completed"}}
        tools.session.add_message(ChatMessage(role="user", content="continue"))
    chat = ChatOrchestrator(tools.session, tools)
    async for _ in chat._handle_tool_calls(
        "", [ToolCall(id="w", name="create_item", arguments={**args, "quantity": 1})], []
    ):
        pass
    assert not tools.session.pending_approvals
    assert "known" in tools.session.messages[-1].content
    commit.assert_awaited_once()
    await propose(tools, "create_item", {**args, "name": "Another desk"})


@pytest.mark.asyncio
async def test_ambiguous_tag_parent_blocks_put(tools):
    g = tools.gateway
    g.get_tag = AsyncMock(
        return_value={"id": "t", "name": "T", "description": "", "color": "", "icon": "", "parent": {"name": "Parent"}}
    )
    g.update_tag = AsyncMock()
    for detail in ({}, {"parentId": "one", "parent": {"id": "two"}}):
        g.get_tag.return_value.update(detail)
        result = await dispatch_write(
            CHAT, "update_tag", {"tag_id": "t", "name": "New"}, g, tools.receipts, uuid4(), "external-writer"
        )
        assert result.status == "rejected"
    g.update_tag.assert_not_awaited()


@pytest.mark.asyncio
async def test_large_tag_receipt_is_bounded_and_replays(tools):
    from homebox_companion.inventory.dispatch import RESULT_BYTES, encoded_size

    key = uuid4()
    g = tools.gateway
    g.list_tags = AsyncMock(return_value=[{"id": "a"}])
    g.update_item.return_value = {"id": "i", "tags": [{"id": str(uuid4())} for _ in range(2600)]}
    for _ in range(2):
        outcome = await dispatch_write(
            CHAT, "update_item", {"item_id": "i", "add_tag_ids": ["a"]}, g, tools.receipts, key, "external-writer"
        )
        assert outcome.tag_count == 2600 and outcome.tags_truncated and len(outcome.tag_ids or []) == 200
        assert encoded_size(outcome.model_dump()) < RESULT_BYTES
    g.update_item.assert_awaited_once()


@pytest.mark.asyncio
async def test_approval_clock_starts_after_slow_sibling_reads(tools):
    from homebox_companion.chat.orchestrator import ChatOrchestrator

    waiting = asyncio.Event()
    ready = asyncio.Event()

    async def slow():
        waiting.set()
        await ready.wait()
        return []

    tools.gateway.list_tags = slow
    chat = ChatOrchestrator(tools.session, tools)
    calls = [
        ToolCall(id="r", name="list_tags", arguments={}),
        ToolCall(id="w", name="create_tag", arguments={"name": "New"}),
    ]

    async def run():
        async for _ in chat._handle_tool_calls("", calls, []):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(waiting.wait(), 3)
    assert not tools.session.pending_approvals
    ready.set()
    await task
    assert len(tools.session.list_pending_approvals()) == 1


@pytest.mark.asyncio
async def test_verified_uuid_group_variants_share_one_lock(tools):
    group = str(uuid4())
    tools.gateway.access.group_id = group
    async with collection_lock(tools.gateway):
        tools.gateway.access.group_id = group.upper()
        assert collection_lock(tools.gateway).locked()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listed", "actual"), [("Fragile", "Fragile - must use adapter"), ("x" * 60, "x" * 60), ("x" * 60, "x" * 59 + "y")]
)
async def test_description_edits_require_current_unabridged_evidence(tools, listed, actual):
    g = tools.gateway
    g.get_item.return_value.update(description=actual)
    g.list_items.return_value = {"items": [{**g.get_item.return_value, "description": listed}], "total": 1}
    g.list_locations = AsyncMock(return_value=[])
    assert (await tools.execute("list_items", {})).success
    args = {"item_id": "i", "description": "Fragile (boxed)"}
    with pytest.raises(QueryError, match="get_item"):
        await propose(tools, "update_item", args)
    assert not tools.session.pending_approvals and not tools.receipts.path.exists()
    g.update_item.assert_not_awaited()
    assert (await tools.execute("get_item", {"item_id": "i"})).success
    assert (await propose(tools, "update_item", args)).baseline


@pytest.mark.asyncio
async def test_cancelled_waiting_write_replays_as_unstarted(tools):
    key = uuid4()
    async with collection_lock(tools.gateway):
        task = asyncio.create_task(write(tools, key))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (await write(tools, key)).status == "rejected"
    tools.gateway.create_tag.assert_not_awaited()
