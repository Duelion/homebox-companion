"""Audience boundaries, durable intent and write safety for the external catalog."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from homebox_companion.chat.tools import CHAT
from homebox_companion.core.exceptions import HomeboxAPIError
from homebox_companion.inventory import commands as c
from homebox_companion.inventory import maintenance as m
from homebox_companion.inventory import templates
from homebox_companion.inventory.dispatch import Permission, QueryError, dispatch_read
from homebox_companion.inventory.explore import Search, Totals
from homebox_companion.inventory.mutations import Mutation, dispatch_write, receipt_binding
from homebox_companion.inventory.queries import revision
from homebox_companion.inventory.receipts import Conflict, Outcome, Receipts, fingerprint
from homebox_companion.tooling import REGISTRATIONS
from homebox_companion.tooling.catalog import Exposure, catalog

MCP = catalog(REGISTRATIONS, audience=Exposure.MCP_ONLY, writes=True, delete=True)
NEW = {
    "get_items",
    "get_delete_dependencies",
    "get_tag",
    "list_entity_types",
    "list_custom_fields",
    "list_custom_field_values",
    "get_inventory_tree",
    "list_maintenance_entries",
    "create_maintenance_entry",
    "update_maintenance_entry",
    "delete_maintenance_entry",
    "list_templates",
    "get_template",
    "create_from_template",
    "update_attachment",
}


def test_exposure_and_disjoint_contracts():
    assert len(MCP) == 34
    assert set(MCP) - set(CHAT) == NEW | {"upload_attachment", "get_attachment", "delete_attachment"}
    assert set(CHAT) - set(MCP) == {"get_statistics", "ensure_asset_ids"}
    for name in set(MCP) & set(CHAT):
        assert MCP[name].permission is CHAT[name].permission
    assert "soldDate" in str(MCP["get_item"].result.model_json_schema())
    assert "soldDate" not in str(CHAT["get_item"].result.model_json_schema())
    assert MCP["get_item"].description != CHAT["get_item"].description
    for name, args in [
        ("list_items", {"has_photo": False}),
        ("get_inventory_statistics", {"root_only": True}),
        ("create_item", {"name": "x", "location_id": "a", "quantity": 0.5}),
        ("update_item", {"item_id": "a", "sold_to": "store"}),
        ("update_tag", {"tag_id": "a", "clear_parent": True}),
        ("create_tag", {"name": "x", "icon": "box"}),
    ]:
        MCP[name].params.model_validate(args)
        with pytest.raises(ValidationError):
            CHAT[name].params.model_validate(args)


@pytest.mark.asyncio
async def test_hidden_operations_unreachable_before_binding():
    reader = catalog(REGISTRATIONS, audience=Exposure.MCP_ONLY)
    writer = catalog(REGISTRATIONS, audience=Exposure.MCP_ONLY, writes=True)
    assert len(reader) == 18 and len(writer) == 29
    assert MCP["delete_maintenance_entry"].permission is Permission.DESTRUCTIVE
    for name in NEW:
        bind = AsyncMock()
        with pytest.raises(QueryError):
            await dispatch_read(CHAT, name, {}, bind)
        if MCP[name].permission is not Permission.READ:
            assert name not in reader
            with pytest.raises(QueryError):
                await dispatch_write(reader, name, {}, MagicMock(), MagicMock(), uuid4(), "external-writer")
        bind.assert_not_called()
    with pytest.raises(QueryError):
        await dispatch_write(
            writer, "delete_maintenance_entry", {}, MagicMock(), MagicMock(), uuid4(), "external-writer"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,args",
    [
        ("create_item", {"name": "Drill", "location_id": "loc", "quantity": 1}),
        ("update_item", {"item_id": "drill", "quantity": 1}),
    ],
)
async def test_v1_integer_receipt_survives_external_quantity_change(tmp_path, operation, args):
    g = MagicMock()
    g.access.identity_scope = "owner"
    g.access.group_id = "collection"
    g.base_url = "http://homebox.test/api/v1"
    key = uuid4()
    old = Receipts(tmp_path / "receipts.sqlite3")
    scope = "external-writer"
    binding = receipt_binding(g, CHAT[operation], CHAT[operation].params.model_validate(args), scope)
    old.reserve(str(key), binding, fingerprint(g.base_url), "owner", "collection", operation)
    old.finish(str(key), Outcome(status="completed", id="drill"))
    old.close()
    store = Receipts(old.path)
    try:
        replay = await dispatch_write(MCP, operation, {**args, "quantity": 1.0}, g, store, key, scope)
        assert replay.id == "drill" and replay.status == "completed"
        with pytest.raises(Conflict):
            await dispatch_write(MCP, operation, {**args, "quantity": 1.2}, g, store, key, scope)
        assert not g.method_calls
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["item", "location"])
async def test_synchronized_replacement_blocked_before_put(tmp_path, target):
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope = "user"
    g.access.group_id = "g"
    g.get_item = AsyncMock(
        return_value={
            "id": "id",
            "entityType": {"isLocation": target == "location"},
            "syncChildEntityLocations": True,
            "children": [],
        }
    )
    store = Receipts(tmp_path / "db")
    try:
        for allowed in [MCP, CHAT]:
            result = await dispatch_write(
                allowed, "update_" + target, {target + "_id": "id", "name": "New"}, g, store, uuid4(), "test"
            )
            assert result.status == "rejected" and "synchronization" in result.message
        g.update_item.assert_not_called()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_filters_validate_before_query_and_preserve_wire_semantics():
    g = MagicMock()
    key = str(uuid4())
    g.list_entity_types = AsyncMock(return_value=[{"id": key, "isLocation": True}])
    for model in (Search, Totals):
        for bad in [
            {"tag_ids": ["bad"]},
            {"entity_type_ids": ["invalid"]},
            {"parent_ids": ["bad"]},
            {"structural_parent_id": "bad"},
            {"tag_match": "all"},
            {"fields": [{"name": "a=b", "value": "y"}]},
        ]:
            with pytest.raises(ValidationError):
                model.model_validate(bad)
        with pytest.raises(QueryError):
            await model(entity_type_ids=[key]).predicates(g)
        g.list_tags = AsyncMock(return_value=[{"id": key}])
        p = model.model_validate(
            {
                "tag_ids": [key],
                "tag_match": "all",
                "has_photo": False,
                "fields": [{"name": "Part", "value": "x=y"}, {"name": "Material", "value": "steel"}],
            }
        )
        assert await p.predicates(g) == {
            "tags": [key],
            "matchAllTags": "true",
            "onlyWithoutPhoto": "true",
            "fields": ["Part=x=y", "Material=steel"],
        }
    g.list_items.assert_not_called()


def test_custom_fields_preserve_value_types_and_reject_unknown_ids():
    keys = [str(uuid4()) for _ in range(4)]
    fields = [
        {"id": k, "type": kind, "name": "Duplicate", kind + "Value": v}
        for k, kind, v in zip(keys, ["text", "number", "boolean", "text"], ["abc", 12, True, "untouched"], strict=True)
    ]
    data = {"fields": fields}

    def edits(pairs):
        return c.ExtendedEdit.model_validate(
            {"item_id": "a", "update_fields": [{"field_id": k, "value": v} for k, v in pairs]}
        )

    c.apply_custom_fields(data, edits(zip(keys[:3], ["", 0, False], strict=True)))
    assert fields[0]["textValue"] == "" and fields[1]["numberValue"] == 0 and fields[2]["booleanValue"] is False
    assert fields[3]["textValue"] == "untouched"
    with pytest.raises(QueryError):
        c.apply_custom_fields(data, edits([(str(uuid4()), "x")]))
    with pytest.raises(ValidationError):
        c.apply_custom_fields(data, edits([(keys[2], 1)]))
    c.apply_custom_fields(data, edits([(keys[3], None)]))
    assert fields[3]["textValue"] == ""


@pytest.mark.asyncio
async def test_unsafe_item_writes_do_not_begin():
    g = MagicMock()
    ctx = Mutation(g, MagicMock(), "key")
    g.get_item = AsyncMock(
        return_value={
            "id": "item",
            "entityType": {"isLocation": False},
            "attachments": [{"id": "file", "type": "attachment", "mimeType": "link/url"}],
        }
    )
    g.list_maintenance = AsyncMock(return_value=[{"id": "work", "itemID": "other"}])
    with pytest.raises(QueryError):
        await m.remove_entry(ctx, m.EntryTarget(item_id="item", entry_id="work"))
    with pytest.raises(QueryError):
        await c.edit_attachment(ctx, c.AttachmentEdit(item_id="item", attachment_id="file", title="New"))
    g.list_tags = AsyncMock(return_value=[{"id": "parent", "parentId": "child"}])
    with pytest.raises(QueryError):
        await c.check_tag_parent(g, "parent", "child")
    g.get_template = AsyncMock(
        return_value=dict(
            id="template",
            name="T",
            description="",
            defaultName="X",
            defaultQuantity=1,
            defaultDescription="",
            defaultLocation={"id": "room"},
            defaultInsured=False,
            defaultManufacturer="",
            defaultModelNumber="",
            defaultLifetimeWarranty=False,
            defaultWarrantyDetails="",
            fields=[{"type": "boolean", "name": "A", "booleanValue": False}],
        )
    )
    with pytest.raises(QueryError, match="complete fields"):
        await templates.instantiate(ctx, templates.FromTemplate(template_id="template"))
    assert not ctx.started


@pytest.mark.asyncio
async def test_large_unlocated_roots_are_paged_without_detail_requests():
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope = "user"
    g.access.group_id = "g"
    rows = [{"id": str(i), "name": f"Item {i:02d}", "quantity": 1} for i in range(35)]
    g.list_items = AsyncMock(return_value={"total": len(rows), "items": rows})
    g.list_locations = AsyncMock(return_value=[])
    g.get_location_tree = AsyncMock(return_value=[])
    bind = AsyncMock(return_value=g)
    result = await dispatch_read(MCP, "get_inventory_tree", {}, bind)
    assert result["total"] == 35 and result["count"] == 25
    rest = await dispatch_read(MCP, "get_inventory_tree", {"continuation": result["continuation"]}, bind)
    assert [r["id"] for r in result["rows"] + rest["rows"]] == [r["id"] for r in rows]
    assert all(r["physical_location_id"] is None for r in rest["rows"])
    g.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_maintenance_cost_is_for_all_matching_entries_and_dates_are_inclusive():
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope = "user"
    g.access.group_id = "g"
    row = dict(itemID="a", itemName="A", name="Service", scheduledDate="", description="")
    g.list_maintenance = AsyncMock(
        return_value=[
            dict(row, id="a", completedDate="2024-02-01", cost="0.1"),
            dict(row, id="b", completedDate="2024-02-29", cost="0.2"),
            dict(row, id="c", completedDate="2024-03-01", cost="8"),
            dict(row, id="d", completedDate="2099-01-01", cost="2"),
        ]
    )
    page = await m.entries(
        g, m.Entries(page_size=1, date_field="completedDate", start_date="2024-02-01", end_date="2024-02-29")
    )
    assert page.count == 1 and page.total == 2 and page.total_cost == "0.3"
    assert (await m.entries(g, m.Entries(status="completed"))).total == 4
    with pytest.raises(ValidationError):
        m.Entries(start_date="2024-02-30")


@pytest.mark.asyncio
async def test_uncertain_delete_replays_safe_evidence_after_restart(tmp_path):
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope, g.access.group_id = "user", "group"
    g.get_tag = AsyncMock(return_value={"id": "t", "name": "Private name"})
    g.list_tags = AsyncMock(return_value=[{"id": "t"}, {"id": "c", "parentId": "t"}])
    g.list_items = AsyncMock(
        side_effect=[
            {"items": [{"id": str(i)} for i in range(100)], "total": 101},
            {"items": [{"id": "last"}], "total": 101},
        ]
    )
    g.delete_tag = AsyncMock(side_effect=TimeoutError("private upstream failure"))
    key = uuid4()

    async def dispatch():
        store = Receipts(tmp_path / "db")
        try:
            return await dispatch_write(MCP, "delete_tag", {"tag_id": "t"}, g, store, key, "external-writer")
        finally:
            store.close()

    first = await dispatch()
    assert first.status == "outcome_unknown" and str(key) not in first.model_dump_json()
    assert first.reason == "mutation_unconfirmed" and "Do not repeat" in first.message
    assert "private" not in first.model_dump_json().lower()
    assert first.dependencies is not None
    assert first.dependencies.relationships["child_tags"].ids == ["c"]
    assignments = first.dependencies.relationships["assignments"]
    assert assignments.count == 101 and len(assignments.ids) == 100 and assignments.truncated
    assert first == await dispatch()
    assert g.list_items.await_count == 2
    g.delete_tag.assert_awaited_once_with("t")


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [{}, {"tags": []}, {"tags": [{"id": "actual"}]}])
async def test_create_receipt_never_echoes_unconfirmed_tags(tmp_path, saved):
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope, g.access.group_id = "user", "group"
    g.get_item = AsyncMock(return_value={"id": "room", "entityType": {"isLocation": True}})
    g.list_tags = AsyncMock(return_value=[{"id": "requested"}])
    g.create_item = AsyncMock(return_value={"id": "tool", **saved})
    store = Receipts(tmp_path / "db")
    try:
        key = uuid4()
        args = {"name": "Private", "location_id": "room", "tag_ids": ["requested"]}
        for _ in range(2):
            result = await dispatch_write(MCP, "create_item", args, g, store, key, "external-writer")
            assert result.status == "completed" and result.id == "tool"
            assert result.verified_fields == (["tag_ids"] if "tags" in saved else [])
            assert result.tag_ids == ([t["id"] for t in saved["tags"]] if "tags" in saved else None)
            assert "requested" not in result.model_dump_json()
        g.create_item.assert_awaited_once()
    finally:
        store.close()


@pytest.fixture
def maintenance_gateway():
    gateway = MagicMock()
    gateway.get_item = AsyncMock(return_value={"id": "lamp", "entityType": {"isLocation": False}})
    gateway.list_maintenance = AsyncMock(
        return_value=[
            {
                "id": "service",
                "itemID": "lamp",
                "name": "Bulb",
                "description": "Warm white",
                "scheduledDate": "2025-03-01",
                "completedDate": "2025-03-02",
                "cost": "12.50",
            }
        ]
    )
    gateway.update_maintenance = AsyncMock(return_value={"id": "service"})
    gateway.delete_maintenance = AsyncMock()
    return gateway


@pytest.mark.asyncio
async def test_stale_maintenance_entry_blocks_edit_and_delete(maintenance_gateway):
    gateway = maintenance_gateway
    ctx = Mutation(gateway, MagicMock(), "key")
    old = {**gateway.list_maintenance.return_value[0], "cost": "10.00"}
    target = m.EntryTarget(item_id="lamp", entry_id="service", expected_revision=revision(old))
    with pytest.raises(QueryError, match="entry changed"):
        await m.save_entry(ctx, m.EntryEdit(**target.model_dump(), name="Replacement"))
    with pytest.raises(QueryError, match="entry changed"):
        await m.remove_entry(ctx, target)
    assert not ctx.started
    gateway.update_maintenance.assert_not_called()
    gateway.delete_maintenance.assert_not_called()


@pytest.mark.asyncio
async def test_maintenance_rename_preserves_dates_cost_and_description(maintenance_gateway):
    ctx = Mutation(maintenance_gateway, MagicMock(), "key")
    result = await m.save_entry(ctx, m.EntryEdit(item_id="lamp", entry_id="service", name="Replacement"))
    maintenance_gateway.update_maintenance.assert_awaited_once_with(
        "service",
        {
            "name": "Replacement",
            "description": "Warm white",
            "scheduledDate": "2025-03-01",
            "completedDate": "2025-03-02",
            "cost": "12.50",
        },
    )
    assert result.status == "completed" and result.id == "service"
    assert result.changed_fields == ["name"]


@pytest.mark.asyncio
async def test_rejected_enrichment_replays_created_id_without_duplicate(tmp_path):
    g = MagicMock()
    g.base_url = "http://test"
    g.access.identity_scope, g.access.group_id = "user", "group"
    g.get_item = AsyncMock(
        side_effect=[
            {"id": "room", "entityType": {"isLocation": True}},
            {"id": "lamp", "name": "Lamp", "entityType": {"isLocation": False}, "parent": {"id": "room"}},
        ]
    )
    g.create_item = AsyncMock(return_value={"id": "lamp"})
    g.update_item = AsyncMock(side_effect=HomeboxAPIError("Rejected", context={"status_code": 422}))
    args = {"name": "Lamp", "location_id": "room", "manufacturer": "Acme"}
    key = uuid4()
    store = Receipts(tmp_path / "db")
    try:
        for _ in range(2):
            outcome = await dispatch_write(MCP, "create_item", args, g, store, key, "external-writer")
            assert outcome.status == "created_incomplete" and outcome.id == "lamp"
        g.create_item.assert_awaited_once()
        g.update_item.assert_awaited_once()
        assert g.update_item.await_args is not None
        item_id, payload = g.update_item.await_args.args
        assert item_id == "lamp" and payload["manufacturer"] == "Acme"
    finally:
        store.close()
