"""Reader policy and projection tests without HTTP or a model."""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from homebox_companion.homebox.client import HomeboxGateway
from homebox_companion.inventory import queries as q
from homebox_companion.inventory.dispatch import Permission, QueryError, dispatch_read
from homebox_companion.tooling.catalog import Exposure, Registration, read_catalog
from homebox_companion.tooling.queries import QUERIES

pytestmark = pytest.mark.unit


def _gateway():
    gateway = MagicMock(spec=HomeboxGateway)
    gateway.base_url = "http://homebox.test"
    gateway.access.identity_scope = "account"
    gateway.access.group_id = "group"
    return gateway


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", list(Permission))
@pytest.mark.parametrize("exposure", list(Exposure))
async def test_allowlist_restricts_both_adapters(permission, exposure):
    op = replace(QUERIES[0].operation, permission=permission)
    entry = Registration(op, exposure)
    for audience in (Exposure.CHAT_ONLY, Exposure.MCP_ONLY):
        catalog = read_catalog([entry], audience=audience)
        visible = permission is Permission.READ and exposure in (Exposure.BOTH, audience)
        assert (op.name in catalog) == visible
        if not visible:
            bind = AsyncMock()
            with pytest.raises(QueryError):
                await dispatch_read(catalog, op.name, {}, bind)
            bind.assert_not_called()
    with pytest.raises(ValueError, match="Duplicate"):
        read_catalog([entry, entry], audience=Exposure.MCP_ONLY)


@pytest.mark.asyncio
async def test_midpage_cursor_and_single_oversize_row(monkeypatch):
    gateway = _gateway()
    gateway.list_tags = AsyncMock(return_value=[{"id": str(i), "name": "ü" * 100} for i in range(9)])
    monkeypatch.setattr(q, "RESULT_BYTES", 7000)
    page = await q.tags(gateway, q.Tags(page_size=5))
    assert 0 < page.count < 5 and page.continuation and page.continuation.page == 1
    ids = []
    while True:
        ids.extend(row["id"] for row in page.rows)
        if not page.continuation:
            break
        with pytest.raises(QueryError):
            await q.tags(gateway, q.Tags(name="other", page_size=5, continuation=page.continuation))
        page = await q.tags(gateway, q.Tags(page_size=5, continuation=page.continuation))
    assert ids == [str(i) for i in range(9)]
    gateway.list_tags.return_value = [{"id": "a", "name": "X" * 5000}]
    with pytest.raises(QueryError, match="exceeds"):
        await q.tags(gateway, q.Tags())


@pytest.mark.asyncio
async def test_attachment_metadata_and_item_detail_are_separate():
    gateway = _gateway()
    gateway.get_item = AsyncMock(
        return_value={
            "id": "a",
            "name": "drill",
            "notes": "private",
            "serialNumber": "private",
            "attachments": [
                {"id": "photo", "title": "drill.jpg", "type": "photo", "filePath": "private", "documentId": "private"},
                {"id": "link", "title": "https://private.test", "mimeType": "link/url", "url": "private"},
            ],
        }
    )
    metadata = await q.attachments(gateway, q.Attachments(item_id="a"))
    assert "private" not in metadata.model_dump_json()
    assert metadata.rows[0]["name"] == "drill.jpg"
    gateway.get_item_by_asset_id = AsyncMock(return_value={"id": "a"})
    gateway.get_item_path = AsyncMock(return_value=[{"id": "shelf", "name": "Shelf"}])
    detail = await q.item(gateway, q.Item(asset_id="000-001"))
    assert detail.item.serial_number == "private"
    assert detail.path[0]["name"] == "Shelf"
    assert "attachments" not in detail.model_dump_json()
    for fields in ({}, {"item_id": "a", "asset_id": "a"}, {"item_id": "../users/self"}):
        with pytest.raises(ValidationError):
            q.Item.model_validate(fields)


@pytest.mark.asyncio
async def test_ambiguous_names_and_parent_classification():
    gateway = _gateway()
    gateway.list_locations = AsyncMock(
        return_value=[
            {"id": "garage", "name": "Garage", "archived": True},
            {"id": "a", "name": "Tools", "parent": {"id": "garage"}},
            {"id": "b", "name": "Tools"},
        ]
    )
    locations = await q.locations(gateway, q.Locations(name="tools"))
    assert locations.count == 2 and locations.rows[0]["path"][0]["name"] == "Garage"
    gateway.list_items = AsyncMock(
        return_value={
            "items": [
                {"id": "1", "name": "drill", "parent": {"id": "garage"}, "serialNumber": "private"},
                {"id": "2", "name": "box", "parent": {"id": "1"}, "notes": "private"},
            ],
            "total": 2,
        }
    )
    items = await q.items(gateway, q.Items())
    assert items.rows[0]["location"]["id"] == "garage"
    assert items.rows[1]["parent"]["id"] == "1"
    assert "private" not in items.model_dump_json()


@pytest.mark.asyncio
async def test_dashboard_is_chat_only_and_references_are_clickable():
    assert "get_statistics" not in read_catalog(QUERIES, audience=Exposure.MCP_ONLY)
    assert "get_statistics" in read_catalog(QUERIES, audience=Exposure.CHAT_ONLY)
    g = _gateway()
    room = {"id": "room", "name": "Office", "entityType": {"isLocation": True}}
    g.list_locations = AsyncMock(return_value=[room])
    g.get_item = AsyncMock(return_value=room)
    g.get_item_path = AsyncMock(return_value=[])
    g.list_tags = AsyncMock(return_value=[{"id": "t", "name": "Tag"}])
    assert (await q.tags(g, q.Tags())).rows[0]["url"].endswith("/items?tags=t")
    assert (await q.locations(g, q.Locations())).rows[0]["url"].endswith("/location/room")
    assert (await q.location(g, q.Location(location_id="room"))).url.endswith("/location/room")
