"""Unit tests for MCP tools.

These tests verify the MCP tool implementations using mocked HomeboxClient
responses. For live integration tests with real Homebox, see the live marker tests.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import HomeboxAuth
from pydantic import ValidationError

from homebox_companion import HomeboxClient, ItemCreate
from homebox_companion.mcp.tools import (
    CreateItemTool,
    GetInventoryStatisticsTool,
    GetItemTool,
    GetLocationTool,
    ListItemsTool,
    ListLocationsTool,
    ListTagsTool,
    UpdateItemTool,
    get_tools,
)
from homebox_companion.mcp.types import ToolPermission, ToolResult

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
# ToolResult Tests
# =============================================================================


class TestToolResult:
    """Tests for ToolResult dataclass."""

    def test_success_result_to_dict(self):
        """Successful result should include data and metadata in dict."""
        result = ToolResult(success=True, data={"id": "123", "name": "Test"})
        expected = {
            "success": True,
            "metadata": {"type": "object", "name": "Test"},
            "data": {"id": "123", "name": "Test"},
        }
        assert result.to_dict() == expected

    def test_success_result_with_list_data(self):
        """List data should include count in metadata."""
        result = ToolResult(success=True, data=[{"id": "1"}, {"id": "2"}, {"id": "3"}])
        expected = {
            "success": True,
            "metadata": {"count": 3, "type": "list"},
            "data": [{"id": "1"}, {"id": "2"}, {"id": "3"}],
        }
        assert result.to_dict() == expected

    def test_success_result_with_empty_list(self):
        """Empty list should show count of 0."""
        result = ToolResult(success=True, data=[])
        expected = {
            "success": True,
            "metadata": {"count": 0, "type": "list"},
            "data": [],
        }
        assert result.to_dict() == expected

    def test_success_result_with_custom_metadata(self):
        """Custom metadata should be included alongside computed metadata."""
        result = ToolResult(
            success=True,
            data=[{"id": "1"}],
            metadata={"custom_field": "value"},
        )
        expected = {
            "success": True,
            "metadata": {"count": 1, "type": "list", "custom_field": "value"},
            "data": [{"id": "1"}],
        }
        assert result.to_dict() == expected

    def test_success_result_with_none_data(self):
        """None data should not include metadata."""
        result = ToolResult(success=True, data=None)
        expected = {"success": True, "data": None}
        assert result.to_dict() == expected

    def test_error_result_to_dict(self):
        """Error result should include error message in dict."""
        result = ToolResult(success=False, error="Something went wrong")
        assert result.to_dict() == {"success": False, "error": "Something went wrong"}


# =============================================================================
# Tool Discovery Tests
# =============================================================================


class TestToolDiscovery:
    """Tests for tool discovery and metadata."""

    READ = {
        "list_locations",
        "get_location",
        "list_tags",
        "list_items",
        "get_item",
        "search_items",
        "get_statistics",
        "get_item_by_asset_id",
        "get_location_tree",
        "get_statistics_by_location",
        "get_statistics_by_tag",
        "get_inventory_statistics",
        "get_item_path",
        "get_attachment",
    }
    WRITE = {
        "create_item",
        "update_item",
        "create_location",
        "create_tag",
        "update_location",
        "update_tag",
        "upload_attachment",
        "ensure_asset_ids",
    }
    DESTRUCTIVE = {"delete_item", "delete_tag", "delete_location"}

    def test_get_tools_returns_all_tools(self):
        names = [tool.name for tool in get_tools()]
        assert self.READ | self.WRITE | self.DESTRUCTIVE <= set(names)
        assert len(names) == len(set(names))

    def test_all_read_tools_have_read_permission(self):
        tools = {tool.name: tool for tool in get_tools()}
        for name in self.READ:
            assert tools[name].permission == ToolPermission.READ, name

    def test_write_tools_have_correct_permissions(self):
        tools = {tool.name: tool for tool in get_tools()}
        for name in self.WRITE:
            assert tools[name].permission == ToolPermission.WRITE, name
        for name in self.DESTRUCTIVE:
            assert tools[name].permission == ToolPermission.DESTRUCTIVE, name

    def test_tools_have_params_class(self):
        """Each tool should have a Params class for schema generation."""
        tools = get_tools()

        for tool in tools:
            assert hasattr(tool, "Params"), f"{tool.name} missing Params class"
            # Verify it can generate JSON schema
            schema = tool.Params.model_json_schema()
            assert schema["type"] == "object" and "properties" in schema, tool.name

        params = {tool.name: tool.Params for tool in tools}
        assert params["get_item"].model_validate({"item_id": "item"}).item_id == "item"
        with pytest.raises(ValidationError):
            params["get_item"].model_validate({})
        create = params["create_item"]
        assert {"name", "location_id"} <= set(create.model_json_schema()["required"])
        assert create.model_validate({"name": "Lamp", "location_id": "room"}).quantity == 1
        with pytest.raises(ValidationError):
            create.model_validate({"name": "Lamp", "location_id": "room", "quantity": 0})


# =============================================================================
# list_locations Tests
# =============================================================================


class TestListLocations:
    """Tests for list_locations tool."""

    @pytest.mark.asyncio
    async def test_returns_locations_on_success(self, mock_client: MagicMock):
        """Should return locations list on successful API call."""
        mock_locations = [
            {"id": "loc1", "name": "Living Room"},
            {"id": "loc2", "name": "Kitchen"},
        ]
        mock_client.list_locations.return_value = mock_locations

        tool = ListLocationsTool()
        params = tool.Params(filter_children=False)
        result = await tool.execute(mock_client, "test-token", params)

        assert result.success is True
        # Tool returns compacted locations with additional fields
        assert len(result.data) == 2
        assert result.data[0]["id"] == "loc1"
        assert result.data[0]["name"] == "Living Room"
        assert result.data[1]["id"] == "loc2"
        assert result.data[1]["name"] == "Kitchen"
        # Verify compact format adds expected fields
        assert "url" in result.data[0]
        assert "itemCount" in result.data[0]
        mock_client.list_locations.assert_called_once_with("test-token", filter_children=None)

    @pytest.mark.asyncio
    async def test_passes_filter_children_parameter(self, mock_client: MagicMock):
        """Should pass filter_children to client when True."""
        mock_client.list_locations.return_value = []

        tool = ListLocationsTool()
        params = tool.Params(filter_children=True)
        await tool.execute(mock_client, "test-token", params)

        mock_client.list_locations.assert_called_once_with("test-token", filter_children=True)

    @pytest.mark.asyncio
    async def test_raises_exception_on_api_error(self, mock_client: MagicMock):
        """Should propagate exception when API call fails.

        Note: Error handling (converting to ToolResult) is done by the
        ToolExecutor, not by individual tools. This keeps tools simple.
        """
        mock_client.list_locations.side_effect = Exception("Connection failed")

        tool = ListLocationsTool()
        params = tool.Params()

        with pytest.raises(Exception, match="Connection failed"):
            await tool.execute(mock_client, "test-token", params)


# =============================================================================
# get_location Tests
# =============================================================================


class TestGetLocation:
    """Tests for get_location tool."""

    @pytest.mark.asyncio
    async def test_returns_location_on_success(self, mock_client: MagicMock):
        """Should return location details on successful API call."""
        mock_location = {
            "id": "loc1",
            "name": "Living Room",
            "children": [{"id": "loc1a", "name": "Shelf"}],
        }
        mock_client.get_location.return_value = mock_location

        tool = GetLocationTool()
        params = tool.Params(location_id="loc1")
        result = await tool.execute(mock_client, "test-token", params)

        assert result.success is True
        # Tool returns LocationView with computed URL and additional fields
        assert result.data["id"] == "loc1"
        assert result.data["name"] == "Living Room"
        assert "url" in result.data  # Computed URL field
        assert len(result.data["children"]) == 1
        assert result.data["children"][0]["id"] == "loc1a"
        mock_client.get_location.assert_called_once_with("test-token", "loc1")

    @pytest.mark.asyncio
    async def test_raises_exception_for_missing_location(self, mock_client: MagicMock):
        """Should propagate exception when location not found.

        Note: Error handling (converting to ToolResult) is done by the
        ToolExecutor, not by individual tools. This keeps tools simple.
        """
        mock_client.get_location.side_effect = Exception("Location not found")

        tool = GetLocationTool()
        params = tool.Params(location_id="nonexistent")

        with pytest.raises(Exception, match="Location not found"):
            await tool.execute(mock_client, "test-token", params)


# =============================================================================
# list_tags Tests
# =============================================================================


class TestListTags:
    """Tests for list_tags tool."""

    @pytest.mark.asyncio
    async def test_returns_tags_on_success(self, mock_client: MagicMock):
        """Should return tags list with URLs on successful API call."""
        mock_tags = [
            {"id": "tag1", "name": "Electronics"},
            {"id": "tag2", "name": "Furniture"},
        ]
        mock_client.list_tags.return_value = mock_tags

        tool = ListTagsTool()
        params = tool.Params()
        result = await tool.execute(mock_client, "test-token", params)

        assert result.success is True
        # Check that URLs were added to each tag
        assert len(result.data) == 2
        assert result.data[0]["id"] == "tag1"
        assert result.data[0]["name"] == "Electronics"
        assert "url" in result.data[0]
        assert "items?tags=tag1" in result.data[0]["url"]
        assert result.data[1]["id"] == "tag2"
        assert result.data[1]["name"] == "Furniture"
        assert "url" in result.data[1]
        assert "items?tags=tag2" in result.data[1]["url"]
        mock_client.list_tags.assert_called_once_with("test-token")


# =============================================================================
# list_items Tests
# =============================================================================


class TestListItems:
    """Tests for list_items tool."""

    @pytest.mark.asyncio
    async def test_returns_items_on_success(self, mock_client: MagicMock):
        """Should return items list on successful API call."""
        mock_items = [
            {"id": "item1", "name": "TV"},
            {"id": "item2", "name": "Couch"},
        ]
        mock_client.list_items.return_value = {
            "items": mock_items,
            "page": 1,
            "pageSize": 50,
            "total": 2,
        }

        tool = ListItemsTool()
        # Use compact=False to get ItemView format (still has computed fields)
        params = tool.Params(compact=False)
        result = await tool.execute(mock_client, "test-token", params)

        assert result.success is True
        # Tool returns dict with items and pagination
        assert len(result.data["items"]) == 2
        # Items are sorted by location/name, so "Couch" comes before "TV"
        assert result.data["items"][0]["id"] == "item2"
        assert result.data["items"][0]["name"] == "Couch"
        assert "url" in result.data["items"][0]  # Computed URL field
        assert result.data["items"][1]["id"] == "item1"
        assert result.data["items"][1]["name"] == "TV"
        # Check pagination metadata is included
        assert "pagination" in result.data
        assert result.data["pagination"]["total"] == 2
        mock_client.list_items.assert_called_once_with(
            "test-token", location_id=None, tag_ids=None, page=None, page_size=50
        )

    @pytest.mark.asyncio
    async def test_filters_by_location(self, mock_client: MagicMock):
        """Should pass location_id filter to client."""
        mock_client.list_items.return_value = {
            "items": [],
            "page": 1,
            "pageSize": 50,
            "total": 0,
        }

        tool = ListItemsTool()
        params = tool.Params(location_id="loc1")
        await tool.execute(mock_client, "test-token", params)

        mock_client.list_items.assert_called_once_with(
            "test-token", location_id="loc1", tag_ids=None, page=None, page_size=50
        )


# =============================================================================
# update_item Tests
# =============================================================================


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
            "parent": {"id": "parent-current"},
        }
        mock_client.get_item.side_effect = [mock_client.get_item.return_value, {"id": expected_parent}]
        mock_client.update_item.return_value = {"id": "item-1", "name": "Existing item"}

        tool = UpdateItemTool()
        validated_params = tool.Params.model_validate({"item_id": "item-1", **params})
        result = await tool.execute(mock_client, "test-token", validated_params)

        assert result.success is True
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
            UpdateItemTool.Params.model_validate({"item_id": "item-1", **params})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("parent_fields", [{"parent": None}, {}])
    async def test_preserves_unparented_item(self, mock_client: MagicMock, parent_fields: dict) -> None:
        mock_client.get_item.return_value = {"id": "item-1", "name": "Existing item", **parent_fields}
        mock_client.update_item.return_value = {"id": "item-1", "name": "Existing item"}

        tool = UpdateItemTool()
        result = await tool.execute(mock_client, "test-token", tool.Params(item_id="item-1"))

        assert result.success is True
        assert mock_client.update_item.await_args.args[2]["parentId"] is None


# =============================================================================
# get_item Tests
# =============================================================================


class TestGetItem:
    """Tests for get_item tool."""

    @pytest.mark.asyncio
    async def test_returns_item_on_success(self, mock_client: MagicMock):
        """Should return full item details on successful API call."""
        mock_item = {
            "id": "item1",
            "name": "Smart TV",
            "description": "65 inch OLED",
            "parent": {"id": "loc1", "name": "Living Room", "entityType": {"isLocation": True}},
            "tags": [{"id": "tag1", "name": "Electronics"}],
        }
        mock_client.get_item.return_value = mock_item

        tool = GetItemTool()
        params = tool.Params(item_id="item1")
        result = await tool.execute(mock_client, "test-token", params)

        assert result.success is True
        # Tool returns ItemView with computed URL and additional fields
        assert result.data["id"] == "item1"
        assert result.data["name"] == "Smart TV"
        assert result.data["description"] == "65 inch OLED"
        assert "url" in result.data  # Computed URL field
        assert result.data["location"]["id"] == "loc1"  # View normalizes parent → location
        assert result.data["location"]["name"] == "Living Room"
        assert len(result.data["tags"]) == 1
        assert result.data["tags"][0]["id"] == "tag1"
        mock_client.get_item.assert_called_once_with("test-token", "item1")

    @pytest.mark.asyncio
    async def test_raises_exception_for_missing_item(self, mock_client: MagicMock):
        """Should propagate exception when item not found.

        Note: Error handling (converting to ToolResult) is done by the
        ToolExecutor, not by individual tools. This keeps tools simple.
        """
        mock_client.get_item.side_effect = Exception("Item not found")

        tool = GetItemTool()
        params = tool.Params(item_id="nonexistent")

        with pytest.raises(Exception, match="Item not found"):
            await tool.execute(mock_client, "test-token", params)


# =============================================================================
# Live Integration Tests (require Docker — see homebox_container fixture)
# =============================================================================


@pytest.mark.live
class TestMCPToolsLive:
    """Live integration tests for MCP tools against Docker Homebox container."""

    @pytest.mark.asyncio
    async def test_list_locations_live(self, homebox_client: HomeboxClient, homebox_auth: HomeboxAuth) -> None:
        """List locations should return data from the Docker test server."""
        tool = ListLocationsTool()
        params = tool.Params()
        result = await tool.execute(homebox_client, homebox_auth.token, params)

        assert result.success is True
        assert isinstance(result.data, list)
        # The seeded test server should have at least some locations.
        assert len(result.data) > 0

    @pytest.mark.asyncio
    async def test_list_tags_live(
        self, homebox_client: HomeboxClient, homebox_auth: HomeboxAuth, known_tag: dict
    ) -> None:
        """List tags should return data from the Docker test server."""
        tool = ListTagsTool()
        params = tool.Params()
        result = await tool.execute(homebox_client, homebox_auth.token, params)

        assert result.success is True
        assert isinstance(result.data, list)
        assert (known_tag["id"], known_tag["name"]) in [(tag["id"], tag["name"]) for tag in result.data]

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

        tool = UpdateItemTool()
        result = await tool.execute(
            homebox_client,
            token,
            tool.Params(item_id=item["id"], location_id=target_location["id"]),
        )

        assert result.success is True
        fresh = await homebox_client.get_item(token, item["id"])
        assert fresh["parent"]["id"] == target_location["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name,params", [("get_item", {"item_id": "drill"}), ("get_item", {"asset_id": "000-001"})]
)
async def test_chat_executor_keeps_custom_fields_in_model_result(mock_client, tool_name, params):
    from chat_helpers import chat_tools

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
        result = await GetInventoryStatisticsTool().execute(
            mock_client, "token", GetInventoryStatisticsTool.Params(tag_name="records")
        )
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
        result = await GetInventoryStatisticsTool().execute(
            mock_client, "token", GetInventoryStatisticsTool.Params(tag_name="Records")
        )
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
        result = await GetInventoryStatisticsTool().execute(
            mock_client,
            "token",
            GetInventoryStatisticsTool.Params(tag_name="Records", unpriced_limit=1, include_priced_items=True),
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
        result = await GetInventoryStatisticsTool().execute(
            mock_client,
            "token",
            GetInventoryStatisticsTool.Params(tag_names=["Records", "games"], unpriced_limit=0),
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
    tool = GetInventoryStatisticsTool()
    result = await tool.execute(mock_client, "token", tool.Params(tag_name="Records", unpriced_limit=3))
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
    tool = GetInventoryStatisticsTool()
    for field, operation, key, expected in [
        ("purchasePrice", "average", "negative", 1),
        ("purchasePrice", "sum", "value", 0),
        ("manufacturer", "completeness", "missing", 1),
        ("quantity", "sum", "value", 4.5),
    ]:
        result = await tool.execute(
            mock_client, "token", tool.Params.model_validate({"field": field, "operation": operation})
        )
        assert result.success and result.data[key] == expected
    with pytest.raises(ValueError):
        tool.Params(field="manufacturer", operation="sum")
    mock_client.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_summary_overlap_counted_in_both_tags_but_once_in_union(mock_client):
    tool = GetInventoryStatisticsTool()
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
    result = await tool.execute(mock_client, "token", tool.Params(tag_names=["A", "B"], unpriced_limit=0))
    assert result.data["unique_total"] == 1000 and result.data["unique_without_purchase_price"] == 999
    assert [row["without_purchase_price"] for row in result.data["tags"]] == [699, 699]
    mock_client.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_stats_snapshot_and_conflicting_tag_rows(mock_client):
    tool = GetInventoryStatisticsTool()
    with pytest.raises(ValueError):
        tool.Params(location_id=" ")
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
        result = await tool.execute(mock_client, "token", tool.Params.model_validate({"location_id": "a", **kwargs}))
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
    assert not (await tool.execute(mock_client, "token", tool.Params(location_id="a", tag_name="X"))).success
    assert not (await tool.execute(mock_client, "token", tool.Params(tag_names=["X", "Y"]))).success


@pytest.mark.asyncio
async def test_stats_bound_lists_and_parallel_detail_reads(mock_client):
    import asyncio

    tool = GetInventoryStatisticsTool()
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
    results = await asyncio.gather(
        *(tool.execute(mock_client, "token", tool.Params(operation="sum")) for _ in range(3))
    )
    assert 1 <= peak <= 10
    for result in results:
        assert result.data["unpriced_items"] == [] and result.data["without_purchase_price"] == 50
    mock_client.list_tags.return_value = [{"id": "x", "name": "X"}, {"id": "y", "name": "Y"}]
    result = await tool.execute(mock_client, "token", tool.Params(tag_names=["X", "Y"], unpriced_limit=1000))
    assert result.data["union"]["unpriced_items_truncated"]
    assert len(result.data["union"]["unpriced_items"]) == 33


@pytest.mark.asyncio
async def test_conflicting_detail_does_not_overwrite_scope(mock_client):
    tool = GetInventoryStatisticsTool()
    mock_client.list_items.return_value = {"items": [{"id": "1", "parent": {"id": "a"}}], "total": 1}
    mock_client.get_item.return_value = {"id": "1", "parent": {"id": "b"}, "name": "x", "purchasePrice": 0}
    assert not (await tool.execute(mock_client, "token", tool.Params())).success


@pytest.mark.asyncio
async def test_stats_rate_limit(mock_client, retry_waits):
    from homebox_companion.core.exceptions import HomeboxAPIError

    mock_client.list_items.return_value = {"items": [{"id": "a", "name": "Lamp"}], "total": 1}
    mock_client.get_item.side_effect = [
        HomeboxAPIError("busy", context={"status_code": 429}),
        {"id": "a", "name": "Lamp", "quantity": 1, "purchasePrice": 15},
    ]
    tool = GetInventoryStatisticsTool()
    result = await tool.execute(mock_client, "token", tool.Params(operation="sum"))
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
    tool = GetInventoryStatisticsTool()
    result = await tool.execute(mock_client, "token", tool.Params(field="purchasePrice", operation="average"))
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
    tool = GetInventoryStatisticsTool()
    spend = await tool.execute(mock_client, "token", tool.Params(operation="sum", list_limit=1))
    assert spend.data["value"] == spend.data["total_spend"] == 101.45
    assert spend.data["denominator"] == 8
    assert spend.data["average_price"] == pytest.approx(101.45 / 8)
    batch = await tool.execute(mock_client, "token", tool.Params(operation="average", price_basis="per_record"))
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
    tool = GetInventoryStatisticsTool()
    assert not (await tool.execute(mock_client, "token", tool.Params(operation="sum"))).success


@pytest.mark.asyncio
async def test_weighted_average_with_zero_and_fractional_quantities(mock_client):
    rows: list[dict[str, object]] = [{"id": "a", "name": "A", "quantity": 0, "purchasePrice": 9}]
    mock_client.list_items.return_value = {"items": rows, "total": 1}
    tool = GetInventoryStatisticsTool()
    assert (await tool.execute(mock_client, "token", tool.Params(operation="average"))).data["value"] is None
    rows[0]["quantity"] = 0.5
    assert (await tool.execute(mock_client, "token", tool.Params(operation="sum"))).data["value"] == 4.5


@pytest.mark.asyncio
async def test_unit_counts_distinguish_zero_missing_and_multiple_copies(mock_client):
    rows = [
        {"id": str(i), "name": str(i), "purchasePrice": price, "quantity": qty}
        for i, (qty, price) in enumerate([(3, 5), (2, 0), (1, None), (0, 10)])
    ]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    tool = GetInventoryStatisticsTool()
    data = (await tool.execute(mock_client, "token", tool.Params(operation="average", unpriced_limit=1))).data
    assert (data["record_count"], data["unit_count"]) == (4, 6)
    assert (data["with_purchase_price"], data["priced_units"]) == (2, 3)
    assert (data["without_purchase_price"], data["unpriced_units"]) == (2, 3)
    assert data["denominator"] == data[data["denominator_basis"]] == 3
    assert data["unpriced_items_truncated"]
    del rows[1]["quantity"]
    incomplete = (await tool.execute(mock_client, "token", tool.Params())).data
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
    locations = ListLocationsTool()
    listed = await locations.execute(mock_client, "token", locations.Params())
    assert listed.data[1]["parentId"] == "room"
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
    tool = GetInventoryStatisticsTool()
    for location, recursive, total, children in [
        ("room", True, 72.5, 1),
        ("room", False, 25, 0),
        ("shelf", True, 47.5, 0),
    ]:
        result = await tool.execute(
            mock_client,
            "token",
            tool.Params(tag_name="Vinyl", location_id=location, recursive=recursive, operation="sum"),
        )
        assert result.success and result.data["total_spend"] == total
        assert result.data["sublocations_included"] == children
    mock_client.list_locations.return_value = [
        {"id": "room", "name": "Music Room", "parent": {"id": "shelf"}},
        *mock_client.list_locations.return_value[1:],
    ]
    result = await tool.execute(mock_client, "token", tool.Params(location_id="room", operation="sum"))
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
    tool = GetInventoryStatisticsTool()
    params = tool.Params(
        tag_names=["Vinyl", "Jazz", "VINYL"], operation="average", include_priced_items=True, list_limit=1
    )
    result = await tool.execute(mock_client, "token", params)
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
    result = await tool.execute(mock_client, "token", tool.Params(tag_names=["Vinyl", "Jazz"], operation="sum"))
    shared = result.data["shared_by_all_tags"]
    assert [item["id"] for item in shared["items"]] == ["0", "1"]
    assert shared["unit_count"] == 3 and not shared["truncated"]
    assert result.data["union"]["total_spend"] == 102.5
    assert mock_client.list_items.await_count == 4
    jazz[0] = dict(jazz[0], quantity=99)
    assert not (await tool.execute(mock_client, "token", params)).success
    mock_client.get_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_mixed_pack_and_unit_costs_preserve_other_multipliers(mock_client):
    rows = [
        {"id": name, "name": name, "quantity": qty, "purchasePrice": price}
        for name, qty, price in [("hinges", 10, 12.5), ("sleeves", 7, 2), ("vinyl", 2, 12.5), ("unknown", 1, 0)]
    ]
    mock_client.list_items.return_value = {"items": rows, "total": len(rows)}
    tool = GetInventoryStatisticsTool()
    result = await tool.execute(
        mock_client, "token", tool.Params(operation="sum", batch_item_ids=["hinges", "outside"])
    )
    assert result.data["total_spend"] == 51.5
    assert result.data["average_price"] == pytest.approx(51.5 / 19)
    assert result.data["batch_items_applied"] == ["hinges"]
    rows[1]["quantity"] = 4
    updated = await tool.execute(mock_client, "token", tool.Params(operation="sum", batch_item_ids=["hinges"]))
    assert updated.data["current_purchase_cost"] == 45.5
    ordinary = await tool.execute(mock_client, "token", tool.Params(operation="sum"))
    assert ordinary.data["batch_items_applied"] == []
    assert ordinary.data["current_purchase_cost"] == 158
    mock_client.get_item.assert_not_awaited()
    with pytest.raises(ValueError):
        tool.Params(operation="sum", price_basis="per_record", batch_item_ids=["hinges"])


@pytest.mark.asyncio
async def test_quantity_change_reports_actual_before_and_saved_units(mock_client):
    mock_client.get_item.return_value = {"id": "i", "name": "Sleeves", "quantity": 10}
    mock_client.update_item.return_value = {"id": "i", "name": "Sleeves", "quantity": 7}
    tool = UpdateItemTool()
    result = await tool.execute(mock_client, "token", tool.Params(item_id="i", quantity=8))
    assert result.to_dict()["metadata"]["quantity_change"] == {"before": 10, "saved": 7, "unit_delta": -3}
    mock_client.get_item.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "get_item", "update_item"])
async def test_chat_create_extended_fields_preserves_created_record(failure):
    client = AsyncMock()
    client.create_item.return_value = {"id": "new", "name": "Hinges"}
    client.get_item.return_value = {
        "id": "new",
        "name": "Hinges",
        "parent": {"id": "loc"},
        "quantity": 2,
        "tags": [{"id": "hardware"}],
    }
    client.update_item.return_value = {"id": "new", "purchasePrice": 0}
    if failure:
        getattr(client, failure).side_effect = TimeoutError()
    tool = CreateItemTool()
    result = await tool.execute(
        client,
        "token",
        tool.Params(
            name="Hinges", location_id="loc", quantity=2, purchase_price=0, manufacturer="ACME", tag_ids=["hardware"]
        ),
    )
    client.create_item.assert_awaited_once()
    assert result.success and result.data["id"] == "new"
    if failure:
        assert result.metadata and "Item created" in result.metadata["warning"]
    else:
        saved = client.update_item.await_args.args[2]
        assert saved["purchasePrice"] == 0 and saved["manufacturer"] == "ACME"
        assert saved["parentId"] == "loc" and saved["tagIds"] == ["hardware"] and saved["quantity"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ids", "revision", "consistent"), [(["b"], "one", False), (["b", "a"], "two", False), (["b", "a"], "one", True)]
)
async def test_tag_intersection_requires_consistent_membership_and_revision(mock_client, ids, revision, consistent):
    tool = GetInventoryStatisticsTool()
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
    result = await tool.execute(mock_client, "token", tool.Params(tag_names=["A", "B"]))
    assert result.success is consistent
    if consistent:
        assert result.data["shared_by_all_tags"]["unit_count"] == 2
