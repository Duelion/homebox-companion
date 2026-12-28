"""Unit tests for MCP tools.

These tests verify the MCP tool implementations using mocked HomeboxClient
responses. For live integration tests with real Homebox, see the live marker tests.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_helpers import chat_tools
from conftest import HomeboxAuth
from inventory_helpers import gateway, mutation
from pydantic import ValidationError

from homebox_companion import HomeboxClient, ItemCreate
from homebox_companion.inventory import queries as q
from homebox_companion.inventory.commands import ItemEdit, edit_item
from homebox_companion.inventory.statistics import StatisticsParams


async def statistics(client, params):
    return await chat_tools(client).execute(
        "get_inventory_statistics", params.model_dump(mode="json", exclude_unset=True)
    )


# =============================================================================
# Test Fixtures
# =============================================================================


@pytest.fixture
def mock_client() -> MagicMock:
    """Create a mock HomeboxClient."""
    client = MagicMock()
    # Make all methods async mocks
    client.list_locations = AsyncMock(return_value=[])
    client.get_location = AsyncMock()
    client.list_tags = AsyncMock()
    client.list_items = AsyncMock()
    client.get_item = AsyncMock()
    client.update_item = AsyncMock()
    return client


# =============================================================================
# Placement tests


class TestUpdateItem:
    """Parent selection keeps the documented compatibility precedence."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("params", "expected_parent"),
        [
            ({"location_id": "location-new"}, "location-new"),
            ({"parent_id": "parent-new"}, "parent-new"),
            ({"clear_parent": True}, None),
            ({}, "parent-current"),
            ({"parent_id": "", "location_id": ""}, "parent-current"),
        ],
    )
    async def test_resolves_parent_once_with_documented_precedence(
        self, mock_client: MagicMock, params: dict[str, object], expected_parent: str | None
    ) -> None:
        mock_client.get_item.return_value = {
            "id": "item-1",
            "name": "Existing item",
            "entityType": {"isLocation": False},
            "parent": {"id": "parent-current"},
        }
        mock_client.get_item.side_effect = [
            mock_client.get_item.return_value,
            {"id": expected_parent, "entityType": {"isLocation": "location_id" in params}},
        ]
        mock_client.update_item.return_value = {"id": "item-1", "name": "Existing item"}

        validated_params = ItemEdit.model_validate({"item_id": "item-1", "notes": "edit", **params})
        result = await edit_item(mutation(mock_client), validated_params)

        assert result.status == "completed"
        payload = mock_client.update_item.await_args.args[2]
        assert payload["parentId"] == expected_parent

    @pytest.mark.parametrize(
        "params",
        [
            {"location_id": "location-new", "parent_id": "parent-new"},
            {"location_id": "location-new", "clear_parent": True},
            {"parent_id": "parent-new", "clear_parent": True},
        ],
    )
    def test_rejects_contradictory_placement_changes(self, params: dict[str, object]) -> None:
        with pytest.raises(ValidationError, match="Pass only one of parent_id, location_id or clear_parent"):
            ItemEdit.model_validate({"item_id": "item-1", **params})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("parent_fields", [{"parent": None}, {}])
    async def test_preserves_unparented_item(self, mock_client: MagicMock, parent_fields: dict) -> None:
        mock_client.get_item.return_value = {
            "id": "item-1",
            "name": "Existing item",
            "entityType": {"isLocation": False},
            **parent_fields,
        }
        mock_client.update_item.return_value = {"id": "item-1", "name": "Existing item"}

        result = await edit_item(mutation(mock_client), ItemEdit(item_id="item-1", notes="edit"))

        assert result.status == "completed"
        assert mock_client.update_item.await_args.args[2]["parentId"] is None


# =============================================================================
# get_item Tests
# =============================================================================


@pytest.mark.live
class TestMCPToolsLive:
    """Live integration tests for MCP tools against Docker Homebox container."""

    @pytest.mark.asyncio
    async def test_list_locations_live(self, homebox_client: HomeboxClient, homebox_auth: HomeboxAuth) -> None:
        """List locations should return data from the Docker test server."""
        result = await q.locations(gateway(homebox_client, homebox_auth.token), q.Locations())
        assert result.rows

    @pytest.mark.asyncio
    async def test_list_tags_live(
        self, homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, known_tag: dict
    ) -> None:
        """List tags should return data from the Docker test server."""
        result = await q.tags(gateway(homebox_client, homebox_auth.token), q.Tags())
        assert (known_tag["id"], known_tag["name"]) in [(tag["id"], tag["name"]) for tag in result.rows]

    @pytest.mark.asyncio
    async def test_update_item_location_persists_after_fresh_upstream_read(
        self,
        homebox_client: HomeboxClient,
        homebox_auth: HomeboxAuth,
        cleanup_items: list[str],
        cleanup_locations: list[str],
    ) -> None:
        """A location-only MCP update must not be overwritten by the old parent."""
        token = homebox_auth.token
        original_location = await homebox_client.create_location(token, "MCP original location")
        target_location = await homebox_client.create_location(token, "MCP target location")
        cleanup_locations.extend([original_location["id"], target_location["id"]])
        item = await homebox_client.create_item(
            token,
            ItemCreate(name="MCP movable item", quantity=1, parent_id=original_location["id"]),
        )
        cleanup_items.append(item["id"])

        await edit_item(
            mutation(homebox_client, token), ItemEdit(item_id=item["id"], location_id=target_location["id"])
        )
        fresh = await homebox_client.get_item(token, item["id"])
        assert fresh["parent"]["id"] == target_location["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name,params", [("get_item", {"item_id": "drill"}), ("get_item", {"asset_id": "000-001"})]
)
async def test_chat_executor_keeps_custom_fields_in_model_result(mock_client, tool_name, params):

    mock_client.get_item_by_asset_id = AsyncMock(return_value={"id": "drill"})
    mock_client.get_item.return_value = {
        "id": "drill",
        "name": "Drill",
        "fields": [{"name": "QA Material", "type": "text", "textValue": "Steel"}],
    }
    mock_client.get_item_path = AsyncMock(return_value=[])
    executor = chat_tools(mock_client)
    result = await executor.execute(tool_name, params)
    assert result.success
    assert result.model_dump()["data"]["item"]["fields"][0]["textValue"] == "Steel"


class TestGetPurchasePriceStatistics:
    @pytest.mark.asyncio
    async def test_counts_all_tag_pages_using_authoritative_prices(self, mock_client):
        mock_client.list_tags.return_value = [{"id": "tag-1", "name": "Records"}]
        entries = [{"id": str(i), "name": f"Record {i}"} for i in range(97)]
        mock_client.list_items.side_effect = [
            {"items": entries[:50], "total": 97},
            {"items": entries[50:], "total": 97},
        ]
        mock_client.get_item.side_effect = lambda token, item_id: {
            **entries[int(item_id)],
            "purchasePrice": 0 if int(item_id) < 49 else 100,
        }
        result = await statistics(mock_client, StatisticsParams(tag_name="records"))
        assert result.success
        assert result.data["total"] == 97
        assert result.data["without_purchase_price"] == 49
        assert result.data["with_purchase_price"] == 48
        assert {item["id"] for item in result.data["unpriced_items"]} == {str(i) for i in range(49)}
        assert mock_client.get_item.await_count == 97
        assert mock_client.list_items.await_count == 2
        assert mock_client.list_items.call_args.kwargs == {"tag_ids": ["tag-1"], "page": 2, "page_size": 50}

    @pytest.mark.asyncio
    async def test_rejects_repeated_pages(self, mock_client):
        mock_client.list_tags.return_value = [{"id": "tag-1", "name": "Records"}]
        mock_client.list_items.return_value = {"items": [{"id": "1", "name": "Record"}], "total": 2}
        mock_client.get_item.return_value = {"id": "1", "name": "Record", "purchasePrice": 0}
        result = await statistics(mock_client, StatisticsParams(tag_name="Records"))
        assert not result.success
        assert mock_client.list_items.await_count == 2

    @pytest.mark.asyncio
    async def test_limits_displayed_items_without_limiting_count_and_can_include_priced_items(self, mock_client):
        mock_client.list_tags.return_value = [{"id": "tag-1", "name": "Records"}]
        entries = [
            {"id": "1", "name": "A priced item", "purchasePrice": 8700},
            {"id": "2", "name": "C unpriced item", "purchasePrice": 0},
            {"id": "3", "name": "B unpriced item", "purchasePrice": None},
        ]
        mock_client.list_items.return_value = {"items": entries, "total": 3}
        mock_client.get_item.side_effect = lambda token, item_id: next(i for i in entries if i["id"] == item_id)
        result = await statistics(
            mock_client,
            StatisticsParams(tag_name="Records", unpriced_limit=1, include_priced_items=True),
        )
        assert result.success
        assert result.data["total"] == 3
        assert result.data["without_purchase_price"] == 2
        assert result.data["unpriced_items_returned"] == 1
        assert [item["id"] for item in result.data["unpriced_items"]] == ["3"]
        assert result.data["priced_items"][0]["purchasePrice"] == 8700
        assert result.data["tag_url"].endswith("/items?tags=tag-1")

    @pytest.mark.asyncio
    async def test_compares_multiple_tags_in_one_tool_call(self, mock_client):
        mock_client.list_tags.return_value = [{"id": "one", "name": "Records"}, {"id": "two", "name": "Games"}]
        mock_client.list_items.side_effect = [
            {"items": [{"id": "1"}], "total": 1},
            {"items": [{"id": "2"}], "total": 1},
        ]
        mock_client.get_item.side_effect = [
            {"id": "1", "name": "Record", "purchasePrice": 0},
            {"id": "2", "name": "Game", "purchasePrice": 99},
        ]
        result = await statistics(
            mock_client,
            StatisticsParams(tag_names=["Records", "games"], unpriced_limit=0),
        )
        assert result.success
        assert [tag["without_purchase_price"] for tag in result.data["tags"]] == [1, 0]
        assert [tag["with_purchase_price"] for tag in result.data["tags"]] == [0, 1]
        assert result.data["tags"][0]["unpriced_items"] == []
        assert mock_client.list_tags.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size,missing", [(96, 48), (97, 49)])
async def test_summary_prices_without_detail_calls(mock_client, size, missing):
    mock_client.list_tags.return_value = [{"id": "tag", "name": "Records"}]
    rows = [{"name": str(i), "id": str(i), "purchasePrice": 0 if i < missing else 20} for i in range(size)]
    mock_client.list_items.side_effect = [{"items": rows[:50], "total": size}, {"items": rows[50:], "total": size}]
    result = await statistics(mock_client, StatisticsParams(tag_name="Records", unpriced_limit=3))
    assert result.success and result.data["without_purchase_price"] == missing
    assert len(result.data["unpriced_items"]) == 3
    mock_client.get_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_inventory_arithmetic_and_blank_fields(mock_client):
    rows = [
        {"id": str(i), "name": str(i), "purchasePrice": i, "manufacturer": "  " if not i else "A", "quantity": 1.5}
        for i in (-1, 0, 1)
    ]
    mock_client.list_items.return_value = {"items": rows, "total": 3}
    for field, operation, key, expected in [
        ("purchasePrice", "average", "negative", 1),
        ("purchasePrice", "sum", "value", 0),
        ("manufacturer", "completeness", "missing", 1),
        ("quantity", "sum", "value", 4.5),
    ]:
        result = await statistics(
            mock_client, StatisticsParams.model_validate({"field": field, "operation": operation})
        )
        assert result.success and result.data[key] == expected
    with pytest.raises(ValueError):
        StatisticsParams(field="manufacturer", operation="sum")
    mock_client.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_summary_overlap_counted_in_both_tags_but_once_in_union(mock_client):
    mock_client.list_tags.return_value = [{"name": "A", "id": "a"}, {"name": "B", "id": "b"}]

    async def page_of_items(token, *, tag_ids, page, page_size):
        offset = 0 if tag_ids == ["a"] else 300
        start = offset + (page - 1) * page_size
        return {
            "total": 700,
            "items": [
                {"id": str(i), "name": str(i), "purchasePrice": int(i == 500)} for i in range(start, start + page_size)
            ],
        }

    mock_client.list_items.side_effect = page_of_items
    result = await statistics(mock_client, StatisticsParams(tag_names=["A", "B"], unpriced_limit=0))
    assert result.data["unique_total"] == 1000 and result.data["unique_without_purchase_price"] == 999
    assert [row["without_purchase_price"] for row in result.data["tags"]] == [699, 699]
    mock_client.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_stats_snapshot_and_conflicting_tag_rows(mock_client):
    with pytest.raises(ValueError):
        StatisticsParams(location_id=" ")
    mock_client.list_locations.return_value = [
        {"name": "A", "id": "a"},
        {"name": "B", "id": "b", "parent": {"id": "a"}},
    ]

    def row(key, price):
        return {"id": key, "name": key, "quantity": 1, "purchasePrice": price, "parent": {"id": "b"}}

    initial = {"items": [row("1", 0), dict(row("2", 1), archived=True)], "total": 2}
    mock_client.list_items.return_value = initial
    leaves = [{"type": "item", "id": row["id"]} for row in initial["items"]]
    child = {"type": "location", "id": "b", "children": leaves}
    mock_client.get_location_tree = AsyncMock(return_value=[{"type": "location", "id": "a", "children": [child]}])
    for kwargs, expected in [({}, 1), ({"recursive": False}, 0), ({"archive": "all"}, 2), ({"archive": "archived"}, 1)]:
        result = await statistics(mock_client, StatisticsParams.model_validate({"location_id": "a", **kwargs}))
        assert result.success and result.data["total"] == expected
    assert mock_client.list_items.await_count == 4
    mock_client.get_location_tree.assert_awaited_with("token", with_items=True)
    mock_client.get_version.assert_not_called()
    mock_client.list_tags.return_value = [{"id": "x", "name": "X"}, {"id": "y", "name": "Y"}]
    mock_client.list_items.side_effect = [
        initial,
        {"items": [row("3", 0)], "total": 1},
        {"items": [row("1", 0)], "total": 1},
        {"items": [row("1", 10)], "total": 1},
    ]
    assert not (await statistics(mock_client, StatisticsParams(location_id="a", tag_name="X"))).success
    assert not (await statistics(mock_client, StatisticsParams(tag_names=["X", "Y"]))).success


@pytest.mark.asyncio
async def test_stats_bound_lists_and_parallel_detail_reads(mock_client):
    import asyncio

    rows = [{"id": str(i), "name": str(i)} for i in range(50)]
    mock_client.list_items.return_value = {"items": rows, "total": 50}
    active = peak = 0

    async def detail(token, key):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        return {"id": key, "name": key, "quantity": 1, "purchasePrice": 0}

    mock_client.get_item.side_effect = detail
    results = await asyncio.gather(*(statistics(mock_client, StatisticsParams(operation="sum")) for _ in range(3)))
    assert 1 <= peak <= 10
    for result in results:
        assert result.data["unpriced_items"] == [] and result.data["without_purchase_price"] == 50
    mock_client.list_tags.return_value = [{"id": "x", "name": "X"}, {"id": "y", "name": "Y"}]
    result = await statistics(mock_client, StatisticsParams(tag_names=["X", "Y"], unpriced_limit=1000))
    assert result.data["union"]["unpriced_items_truncated"]
    assert len(result.data["union"]["unpriced_items"]) == 33


@pytest.mark.asyncio
async def test_conflicting_detail_does_not_overwrite_scope(mock_client):
    mock_client.list_items.return_value = {"items": [{"id": "1", "parent": {"id": "a"}}], "total": 1}
    mock_client.get_item.return_value = {"id": "1", "parent": {"id": "b"}, "name": "x", "purchasePrice": 0}
    assert not (await statistics(mock_client, StatisticsParams())).success


@pytest.mark.asyncio
async def test_stats_rate_limit(mock_client, retry_waits):
    from homebox_companion.core.exceptions import HomeboxAPIError

    mock_client.list_items.return_value = {"items": [{"id": "a", "name": "Lamp"}], "total": 1}
    mock_client.get_item.side_effect = [
        HomeboxAPIError("busy", context={"status_code": 429}),
        {"id": "a", "name": "Lamp", "quantity": 1, "purchasePrice": 15},
    ]
    result = await statistics(mock_client, StatisticsParams(operation="sum"))
    assert result.success and result.data["value"] == 15
    assert [attempt.args for attempt in mock_client.get_item.await_args_list] == [("token", "a"), ("token", "a")]
    assert len(retry_waits) == 1 and 1 <= retry_waits[0] <= 1.1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prices", "count", "average"), [([100, 0, None], 1, 100), ([0, 0], 0, None), ([-10, 0, 30], 2, 10)]
)
async def test_average_counts_only_priced_records(mock_client, prices, count, average):
    rows = [{"id": str(i), "name": "Item", "quantity": 1, "purchasePrice": price} for i, price in enumerate(prices)]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    result = await statistics(mock_client, StatisticsParams(field="purchasePrice", operation="average"))
    assert result.success
    assert result.data["denominator"] == result.data["with_purchase_price"] == count
    assert result.data["value"] == average
    assert result.data["zero"] == prices.count(0)


@pytest.mark.asyncio
async def test_statistics_spending_uses_actual_copies_and_explicit_batch_prices(mock_client):
    rows = [
        {"id": str(i), "name": str(i), "quantity": q, "purchasePrice": price}
        for i, (q, price) in enumerate([(2, 12.5), (3, 7.5), (1, 25), (1, 10), (1, 18.95), (1, 0), (4, None)])
    ]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    spend = await statistics(mock_client, StatisticsParams(operation="sum", list_limit=1))
    assert spend.data["value"] == spend.data["total_spend"] == 101.45
    assert spend.data["denominator"] == 8
    assert spend.data["average_price"] == pytest.approx(101.45 / 8)
    batch = await statistics(mock_client, StatisticsParams(operation="average", price_basis="per_record"))
    assert batch.data["value"] == pytest.approx(73.95 / 5)
    assert batch.data["total_spend"] == 73.95
    mock_client.get_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", [None, -1, "NaN", "Infinity", "bad"])
async def test_bad_quantity_cannot_produce_plausible_spending(mock_client, quantity):
    mock_client.list_items.return_value = {
        "items": [{"id": "a", "name": "a", "quantity": quantity, "purchasePrice": 5}],
        "total": 1,
    }
    assert not (await statistics(mock_client, StatisticsParams(operation="sum"))).success


@pytest.mark.asyncio
async def test_weighted_average_with_zero_and_fractional_quantities(mock_client):
    rows: list[dict[str, object]] = [{"id": "a", "name": "A", "quantity": 0, "purchasePrice": 9}]
    mock_client.list_items.return_value = {"items": rows, "total": 1}
    assert (await statistics(mock_client, StatisticsParams(operation="average"))).data["value"] is None
    rows[0]["quantity"] = 0.5
    assert (await statistics(mock_client, StatisticsParams(operation="sum"))).data["value"] == 4.5


@pytest.mark.asyncio
async def test_unit_counts_distinguish_zero_missing_and_multiple_copies(mock_client):
    rows = [
        {"id": str(i), "name": str(i), "purchasePrice": price, "quantity": qty}
        for i, (qty, price) in enumerate([(3, 5), (2, 0), (1, None), (0, 10)])
    ]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    data = (await statistics(mock_client, StatisticsParams(operation="average", unpriced_limit=1))).data
    assert (data["record_count"], data["unit_count"]) == (4, 6)
    assert (data["with_purchase_price"], data["priced_units"]) == (2, 3)
    assert (data["without_purchase_price"], data["unpriced_units"]) == (2, 3)
    assert data["denominator"] == data[data["denominator_basis"]] == 3
    assert data["unpriced_items_truncated"]
    del rows[1]["quantity"]
    incomplete = (await statistics(mock_client, StatisticsParams())).data
    assert incomplete["unit_count"] is None and incomplete["unpriced_units"] is None
    assert incomplete["record_count"] == 4 and incomplete["priced_units"] == 3
    mock_client.get_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_room_spend_includes_shelf_once_with_same_tag_and_unit_prices(mock_client):
    mock_client.list_locations.return_value = [
        {"id": "room", "name": "Music Room"},
        {"id": "shelf", "name": "Walnut Shelf", "parent": {"id": "room"}},
        {"id": "attic", "name": "Attic"},
    ]
    listed = await q.locations(gateway(mock_client), q.Locations())
    assert listed.rows[1]["parent_id"] == "room"
    mock_client.list_tags.return_value = [{"name": "Vinyl", "id": "v"}]
    rows = [
        {"id": str(i), "name": str(i), "parent": {"id": parent}, "quantity": qty, "purchasePrice": price}
        for i, (parent, qty, price) in enumerate(
            [("room", 1, 25), ("shelf", 2, 12.50), ("shelf", 3, 7.50), ("attic", 1, 10), ("room", 10, 2)]
        )
    ]

    async def items(token, **kwargs):
        batch = rows[:-1] if kwargs.get("tag_ids") else rows
        return {"items": batch, "total": len(batch)}

    mock_client.list_items.side_effect = items

    def location_node(key, *items):
        return {"type": "location", "id": key, "children": [{"type": "item", "id": item} for item in items]}

    room = location_node("room", "0", "4")
    room["children"].append(location_node("shelf", "1", "2"))
    mock_client.get_location_tree = AsyncMock(return_value=[room, location_node("attic", "3")])
    for location, recursive, total, children in [
        ("room", True, 72.5, 1),
        ("room", False, 25, 0),
        ("shelf", True, 47.5, 0),
    ]:
        result = await statistics(
            mock_client,
            StatisticsParams(tag_name="Vinyl", location_id=location, recursive=recursive, operation="sum"),
        )
        assert result.success and result.data["total_spend"] == total
        assert result.data["sublocations_included"] == children
    mock_client.list_locations.return_value = [
        {"id": "room", "name": "Music Room", "parent": {"id": "shelf"}},
        *mock_client.list_locations.return_value[1:],
    ]
    result = await statistics(mock_client, StatisticsParams(location_id="room", operation="sum"))
    assert not result.success and not result.data


@pytest.mark.asyncio
async def test_tag_union_weights_each_shared_item_once_and_rejects_quantity_changes(mock_client):
    mock_client.list_tags.return_value = [{"name": "Vinyl", "id": "v"}, {"name": "Jazz", "id": "j"}]
    rows = [
        {"id": str(i), "name": str(i), "quantity": q, "purchasePrice": price}
        for i, (q, price) in enumerate([(2, 12.5), (1, 18.95), (3, 7.5), (1, 25), (1, 10), (1, 0), (1, 20)])
    ]
    vinyl = rows[:-1]
    jazz = [rows[0], rows[1], rows[-1]]

    async def read(token, *, tag_ids, **kwargs):
        batch = vinyl if tag_ids == ["v"] else jazz
        return {"total": len(batch), "items": batch}

    mock_client.list_items.side_effect = read
    params = StatisticsParams(
        tag_names=["Vinyl", "Jazz", "VINYL"], operation="average", include_priced_items=True, list_limit=1
    )
    result = await statistics(mock_client, params)
    data = result.data
    assert [tag["total_spend"] for tag in data["tags"]] == [101.45, 63.95]
    assert (data["unique_total"], data["unique_units"], data["unique_priced_units"], data["unique_unpriced_units"]) == (
        7,
        10,
        9,
        1,
    )
    assert data["union"]["total_spend"] == 121.45
    assert data["union"]["average_price"] == pytest.approx(121.45 / 9)
    assert data["union"]["priced_items_truncated"]
    assert mock_client.list_items.await_count == 2
    assert data["shared_by_all_tags"]["truncated"]
    rows[1]["purchasePrice"] = 0
    result = await statistics(mock_client, StatisticsParams(tag_names=["Vinyl", "Jazz"], operation="sum"))
    shared = result.data["shared_by_all_tags"]
    assert [item["id"] for item in shared["items"]] == ["0", "1"]
    assert shared["unit_count"] == 3 and not shared["truncated"]
    assert result.data["union"]["total_spend"] == 102.5
    assert mock_client.list_items.await_count == 4
    jazz[0] = dict(jazz[0], quantity=99)
    assert not (await statistics(mock_client, params)).success
    mock_client.get_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_mixed_pack_and_unit_costs_preserve_other_multipliers(mock_client):
    rows = [
        {"id": name, "name": name, "quantity": qty, "purchasePrice": price}
        for name, qty, price in [("hinges", 10, 12.5), ("sleeves", 7, 2), ("vinyl", 2, 12.5), ("unknown", 1, 0)]
    ]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    result = await statistics(mock_client, StatisticsParams(operation="sum", batch_item_ids=["hinges", "outside"]))
    assert result.data["total_spend"] == 51.5
    assert result.data["average_price"] == pytest.approx(51.5 / 19)
    assert result.data["batch_items_applied"] == ["hinges"]
    rows[1]["quantity"] = 4
    updated = await statistics(mock_client, StatisticsParams(operation="sum", batch_item_ids=["hinges"]))
    assert updated.data["current_purchase_cost"] == 45.5
    ordinary = await statistics(mock_client, StatisticsParams(operation="sum"))
    assert ordinary.data["batch_items_applied"] == []
    assert ordinary.data["current_purchase_cost"] == 158
    mock_client.get_item.assert_not_awaited()
    with pytest.raises(ValueError):
        StatisticsParams(operation="sum", price_basis="per_record", batch_item_ids=["hinges"])


@pytest.mark.asyncio
async def test_quantity_change_reports_actual_before_and_saved_units(mock_client):
    mock_client.get_item.return_value = {
        "id": "i",
        "name": "Sleeves",
        "quantity": 10,
        "entityType": {"isLocation": False},
    }
    mock_client.update_item.return_value = {"id": "i", "name": "Sleeves", "quantity": 7}
    result = await edit_item(mutation(mock_client), ItemEdit(item_id="i", quantity=8))
    assert result.quantity_change == {"before": 10, "saved": 7, "unit_delta": -3}
    mock_client.get_item.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "get_item", "update_item"])
async def test_chat_create_extended_fields_preserves_created_record(failure, tmp_path):
    client = MagicMock()
    client.create_item = AsyncMock()
    client.get_item = AsyncMock()
    client.update_item = AsyncMock()
    client.list_tags = AsyncMock()
    client.create_item.return_value = {"id": "new", "name": "Hinges"}
    client.get_item.return_value = {
        "id": "new",
        "name": "Hinges",
        "parent": {"id": "loc"},
        "quantity": 2,
        "tags": [{"id": "hardware"}],
    }
    client.update_item.return_value = {"id": "new", "purchasePrice": 0}
    from uuid import uuid4

    from homebox_companion.chat.tools import CHAT
    from homebox_companion.inventory.mutations import dispatch_write
    from homebox_companion.inventory.receipts import Receipts

    row = client.get_item.return_value

    async def read(token, key):
        if key == "loc":
            return {"id": "loc", "entityType": {"isLocation": True}}
        if failure == "get_item":
            raise TimeoutError
        return {**row, "entityType": {"isLocation": False}}

    client.get_item.side_effect = read
    client.list_tags.return_value = [{"id": "hardware"}]
    if failure == "update_item":
        client.update_item.side_effect = TimeoutError()
    g = chat_tools(client).gateway
    store = Receipts(tmp_path / "receipts.db")
    try:
        result = await dispatch_write(
            CHAT,
            "create_item",
            dict(
                name="Hinges",
                location_id="loc",
                quantity=2,
                purchase_price=0,
                manufacturer="ACME",
                tag_ids=["hardware"],
            ),
            g,
            store,
            uuid4(),
            "test",
        )
    finally:
        store.close()
    client.create_item.assert_awaited_once()
    assert result.id == "new"
    if failure:
        assert result.status == "outcome_unknown"
    else:
        assert client.update_item.await_args is not None
        saved = client.update_item.await_args.args[2]
        assert saved["purchasePrice"] == 0 and saved["manufacturer"] == "ACME"
        assert saved["parentId"] == "loc" and saved["tagIds"] == ["hardware"] and saved["quantity"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ids", "revision", "consistent"), [(["b"], "one", False), (["b", "a"], "two", False), (["b", "a"], "one", True)]
)
async def test_tag_intersection_requires_consistent_membership_and_revision(mock_client, ids, revision, consistent):
    mock_client.list_tags.return_value = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]

    def page(tags, updated):
        item = {
            "id": "lamp",
            "name": "Lamp",
            "quantity": 2,
            "purchasePrice": 12,
            "updatedAt": updated,
            "tags": [{"id": i} for i in tags],
        }
        return {"items": [item], "total": 1}

    mock_client.list_items.side_effect = [page(["a"] if ids == ["b"] else ["a", "b"], "one"), page(ids, revision)]
    result = await statistics(mock_client, StatisticsParams(tag_names=["A", "B"]))
    assert result.success is consistent
    if consistent:
        assert result.data["shared_by_all_tags"]["unit_count"] == 2
