"""MCP tool definitions for Homebox operations.

This module defines the tools that the MCP server exposes to LLM assistants.
Each tool is a frozen dataclass with a nested Pydantic Params model for
automatic JSON schema generation and parameter validation.

Tool Classification:
- READ: Auto-execute, no approval needed
- WRITE: Requires explicit user approval
- DESTRUCTIVE: Requires approval + additional confirmation

Tools are registered using the @register_tool decorator for explicit discovery.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, cast
from weakref import WeakValueDictionary

from loguru import logger
from pydantic import Field, field_validator, model_validator

from ..core.exceptions import HomeboxAPIError, HomeboxConnectionError, HomeboxTimeoutError
from ..homebox.relationships import item_update_payload, preflight_item_placement, validate_placement_changes
from ..homebox.views import CompactItemView, ItemView, LocationView, add_tree_urls
from .types import Tool, ToolParams, ToolPermission, ToolResult

if TYPE_CHECKING:
    from ..homebox.client import HomeboxClient


# =============================================================================
# TOOL REGISTRY
# =============================================================================

# The registry contains tools with different Params models, so its type parameter
# is erased at this boundary. A concrete Tool[ParamsT] retains the relationship.
_TOOL_REGISTRY: list[type[Tool[Any]]] = []


def register_tool[T: Tool[Any]](cls: type[T]) -> type[T]:
    """Decorator to register a tool class for discovery.

    This provides explicit tool registration rather than fragile
    introspection-based discovery.

    Example:
        >>> @register_tool
        ... @dataclass(frozen=True)
        ... class MyTool:
        ...     name: str = "my_tool"
        ...     ...
    """
    _TOOL_REGISTRY.append(cls)
    return cls


def get_tools() -> list[Tool[Any]]:
    """Get all registered tool instances.

    Returns:
        List of tool instances, each satisfying the Tool protocol.
    """
    return [cls() for cls in _TOOL_REGISTRY]


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def _index_locations(locations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {loc["id"]: loc for loc in locations if loc.get("id")}


async def _location_index(client: HomeboxClient, token: str) -> dict[str, dict[str, Any]] | None:
    """Index all locations, archived ones included, by ID.

    Item summaries from list and search omit the parent's entity type, so these
    IDs are what tells a parent location apart from a containing item. Archived
    locations still parent items, so they must be classified too. The index only
    enriches results, so a failed fetch leaves parents unclassified instead of
    failing the read.
    """
    try:
        return _index_locations(await client.list_locations(token, include_archived=True))
    except (HomeboxAPIError, HomeboxConnectionError, HomeboxTimeoutError) as e:
        logger.warning(f"Could not load locations to classify item parents: {e}")
        return None


def _build_item_views(
    items: list[dict[str, Any]],
    *,
    compact: bool,
    location_index: dict[str, dict[str, Any]] | None,
    filter_location_id: str | None = None,
) -> list[dict[str, Any]]:
    """Convert item summaries to LLM views with classified relationships.

    A location filter matches items placed directly in that location and, on
    Homebox 0.27, items whose own location override names it; both live there,
    including override matches nested in a container stored elsewhere.
    """
    view_type = CompactItemView if compact else ItemView
    views = [view_type.from_dict(item, location_ids=location_index) for item in items]

    filter_location = location_index.get(filter_location_id) if location_index and filter_location_id else None
    if filter_location is not None:
        for view in views:
            if view.location is None:
                view.location = LocationView(id=filter_location["id"], name=filter_location.get("name") or "")

    return [view.model_dump(by_alias=True) for view in views]


def _sort_items_by_location_and_name(items: list[dict]) -> list[dict]:
    """Sort items by location name, then containing item, then item name.

    This helps the AI parse results more efficiently by grouping items
    by location and maintaining alphabetical order within each location.

    Args:
        items: List of item view dicts with 'name', 'location' and 'parent' fields.

    Returns:
        Sorted list of items.
    """
    return sorted(
        items,
        key=lambda item: (
            (item.get("location") or {}).get("name", "").lower(),
            (item.get("parent") or {}).get("name", "").lower(),
            item.get("name", "").lower(),
        ),
    )


# =============================================================================
# READ-ONLY TOOLS
# =============================================================================


@register_tool
@dataclass(frozen=True)
class ListLocationsTool:
    """List all locations in Homebox inventory."""

    name: str = "list_locations"
    description: str = (
        "List all locations in Homebox inventory. Returns name, id, parentId, itemCount, and url "
        "for each location. Use this for listing/displaying locations - do NOT call "
        "get_location for each result."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        filter_children: bool = Field(
            default=False,
            description="If true, only return top-level locations",
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        locations = await client.list_locations(
            token,
            filter_children=params.filter_children or None,
        )
        # Convert to LocationView for URL generation
        locations = [
            {
                **LocationView.from_dict(loc).model_dump(by_alias=True),
                "parentId": (loc.get("parent") or {}).get("id", loc.get("parentId")),
            }
            for loc in locations
        ]
        logger.debug(f"list_locations returned {len(locations)} locations")
        return ToolResult(success=True, data=locations)


@register_tool
@dataclass(frozen=True)
class GetLocationTool:
    """Get a specific location with its child locations."""

    name: str = "get_location"
    description: str = (
        "Get a specific location's details including child locations. "
        "Only use this when user asks about a location's children or hierarchy - "
        "NOT needed for basic location listing."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        location_id: str = Field(description="The ID of the location to fetch")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        location = await client.get_location(token, params.location_id)
        # Convert to LocationView for URL generation
        location_view = LocationView.from_dict(location).model_dump(by_alias=True)
        logger.debug(f"get_location returned location: {location.get('name', 'unknown')}")
        return ToolResult(success=True, data=location_view)


@register_tool
@dataclass(frozen=True)
class ListTagsTool:
    """List all tags available for categorizing items."""

    name: str = "list_tags"
    description: str = "List all tags available for categorizing items"
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        pass  # No parameters needed

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        from ..core.config import settings

        tags = await client.list_tags(token)
        logger.debug(f"list_tags returned {len(tags)} tags")

        # Add URL to each tag for easy linking in chat
        base_url = settings.effective_link_base_url
        enriched_tags = [{**tag, "url": f"{base_url}/items?tags={tag.get('id', '')}"} for tag in tags]

        return ToolResult(success=True, data=enriched_tags)


@register_tool
@dataclass(frozen=True)
class ListItemsTool:
    """List items in the inventory with optional filtering and pagination."""

    name: str = "list_items"
    description: str = (
        "List items in the inventory with optional filtering. "
        "For lists filtered by purchase price, including follow-ups, use get_inventory_statistics instead. "
        "Set page_size to the user's requested count (e.g., 'list 100 items' -> page_size=100). "
        "For text-based searches, prefer using search_items instead. A location filter returns only items placed "
        "directly in that location (and items whose own location is set there), not items inside containers there; "
        "use get_location_tree with with_items=true for everything in a location. Items nested in a parent item may "
        "have an unknown location; use get_item when physical whereabouts matter."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        location_name: str | None = Field(
            default=None,
            description=(
                "Location name to filter items by (case-insensitive). "
                "Use this when the user specifies a location by name like 'Garage' or 'Kitchen'."
            ),
        )
        location_id: str | None = Field(
            default=None,
            description="Location UUID to filter items by. Use location_name instead when possible.",
        )
        tag_ids: list[str] | None = Field(
            default=None,
            description="Optional list of tag IDs to filter items by",
        )
        page: int | None = Field(
            default=None,
            description="Optional page number (1-indexed) for pagination",
        )
        page_size: int = Field(
            default=50,
            description="Number of items to return. Use the user's requested count if specified.",
        )
        compact: bool = Field(
            default=True,
            description=(
                "If true, return only essential fields (id, name, location, quantity, tags) "
                "to reduce payload size. Set to false for expanded summaries. "
                "Custom fields may be absent from summaries; "
                "fetch get_item or get_item_by_asset_id for authoritative custom field values."
            ),
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        # Resolve location_name to location_id if provided
        resolved_location_id = params.location_id
        location_index: dict[str, dict[str, Any]] | None = None
        if params.location_name and not params.location_id:
            # One fetch serves both name resolution and parent classification
            locations = await client.list_locations(token, include_archived=True)
            location_index = _index_locations(locations)
            # Find ALL matching locations (case-insensitive), preferring active ones
            name = params.location_name.lower()
            matches = [loc for loc in locations if (loc.get("name") or "").lower() == name]
            matches = [loc for loc in matches if not loc.get("archived")] or matches

            if not matches:
                return ToolResult(
                    success=False,
                    error=f"Location '{params.location_name}' not found",
                )

            if len(matches) > 1:
                # Ambiguous: multiple locations with same name
                match_ids = [m.get("id", "unknown") for m in matches]
                logger.warning(
                    f"list_items: location_name '{params.location_name}' matched "
                    f"{len(matches)} locations: {match_ids}. Using first match."
                )
                return ToolResult(
                    success=False,
                    error=(
                        f"Ambiguous location name '{params.location_name}' matches "
                        f"{len(matches)} locations. Use location_id instead: {match_ids}"
                    ),
                )

            # Single match - use it
            resolved_location_id = matches[0].get("id")
            logger.debug(f"list_items: resolved location_name '{params.location_name}' to id '{resolved_location_id}'")

        list_request = client.list_items(
            token,
            location_id=resolved_location_id,
            tag_ids=params.tag_ids,
            page=params.page,
            page_size=params.page_size,
        )
        if location_index is None:
            response, location_index = await asyncio.gather(list_request, _location_index(client, token))
        else:
            response = await list_request

        # Extract items from pagination response
        items = _build_item_views(
            response.get("items", []),
            compact=params.compact,
            location_index=location_index,
            filter_location_id=resolved_location_id,
        )

        # Sort by location name, then item name for easier AI parsing
        items = _sort_items_by_location_and_name(items)
        logger.debug(f"list_items returned {len(items)} items (sorted by location/name)")

        # Include pagination metadata so LLM knows if there are more items
        return ToolResult(
            success=True,
            data={
                "items": items,
                "pagination": {
                    "page": response.get("page", 1),
                    "page_size": response.get("pageSize", params.page_size),
                    "total": response.get("total", len(items)),
                    "items_returned": len(items),
                },
            },
        )


@register_tool
@dataclass(frozen=True)
class SearchItemsTool:
    """Search items by text query."""

    name: str = "search_items"
    description: str = (
        "Search items by text query. Use for semantic searches like 'find rope'. "
        "Set page_size to the user's requested count if specified. Items nested in a parent item may "
        "have an unknown location; use get_item when physical whereabouts matter."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        query: str = Field(description="Search query string (searches name, description, etc.)")
        page: int | None = Field(
            default=None,
            description="Optional page number (1-indexed) for pagination",
        )
        page_size: int = Field(
            default=50,
            description="Number of items to return. Use the user's requested count if specified.",
        )
        compact: bool = Field(
            default=True,
            description=(
                "If true, return only essential fields (id, name, location, quantity, tags). "
                "Set to false for expanded summaries. Custom fields may be absent from summaries; "
                "fetch get_item or get_item_by_asset_id for authoritative custom field values."
            ),
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        response, location_index = await asyncio.gather(
            client.list_items(
                token,
                query=params.query,
                page=params.page,
                page_size=params.page_size,
            ),
            _location_index(client, token),
        )

        # Extract items from pagination response
        items = _build_item_views(
            response.get("items", []),
            compact=params.compact,
            location_index=location_index,
        )

        # Sort by location name, then item name for easier AI parsing
        items = _sort_items_by_location_and_name(items)
        logger.debug(f"search_items('{params.query}') returned {len(items)} items (sorted by location/name)")

        # Include pagination metadata so LLM knows if there are more items
        return ToolResult(
            success=True,
            data={
                **(
                    {
                        "price_check": (
                            "For a purchase question about a specific multi-unit match, call get_item before quoting a "
                            "price. This search cannot establish whether the price covers a pack. Check notes against "
                            "quantity times purchasePrice. If the stored price itself is a confirmed whole-pack total, "
                            "pass its ID in batch_item_ids for every related cost query."
                        )
                    }
                    if any(item["quantity"] > 1 for item in items)
                    else {}
                ),
                "items": items,
                "pagination": {
                    "page": response.get("page", 1),
                    "page_size": response.get("pageSize", params.page_size),
                    "total": response.get("total", len(items)),
                    "items_returned": len(items),
                },
            },
        )


@register_tool
@dataclass(frozen=True)
class GetItemTool:
    """Get full item details by ID."""

    name: str = "get_item"
    description: str = (
        "Get full item details by ID, including typed custom fields, its immediate parent item "
        "and resolved physical location."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item to fetch")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        item = await client.get_item(token, params.item_id)
        # Use ItemView for consistent URL generation
        item_view = ItemView.from_dict(item, untyped_parent_is_item=True).model_dump(by_alias=True)
        logger.debug(f"get_item returned item: {item.get('name', 'unknown')}")
        return ToolResult(success=True, data=item_view)


@register_tool
@dataclass(frozen=True)
class GetStatisticsTool:
    """Get inventory statistics overview."""

    name: str = "get_statistics"
    description: str = (
        "Dashboard overview for group metadata, locations and tags. totalItems counts records only. "
        "For item counts, quantities or purchase cost use get_inventory_statistics instead."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        pass  # No parameters needed

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        stats = await client.get_statistics(token)
        logger.debug(f"get_statistics returned: {stats.get('totalItems', 0)} items")
        return ToolResult(success=True, data=stats)


@register_tool
@dataclass(frozen=True)
class GetItemByAssetIdTool:
    """Get item by its asset ID."""

    name: str = "get_item_by_asset_id"
    description: str = (
        "Get item by its asset ID. Look up an item using its printed asset ID "
        "(e.g., '000-085'). Returns full details including typed custom fields. "
        "Useful for barcode scanning or when user provides an asset ID."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        asset_id: str = Field(description="The asset ID to look up (e.g., '000-085')")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        # The asset endpoint returns a summary without the parent's entity type or
        # resolved location; fetch the details to report both relationships.
        summary = await client.get_item_by_asset_id(token, params.asset_id)
        item = await client.get_item(token, summary["id"])
        # Use ItemView for consistent URL generation
        item_view = ItemView.from_dict(item, untyped_parent_is_item=True).model_dump(by_alias=True)
        logger.debug(f"get_item_by_asset_id({params.asset_id}) returned: {item.get('name', 'unknown')}")
        return ToolResult(success=True, data=item_view)


@register_tool
@dataclass(frozen=True)
class GetLocationTreeTool:
    """Get hierarchical location tree."""

    name: str = "get_location_tree"
    description: str = (
        "Get hierarchical location tree. Returns locations in a tree structure "
        "showing parent-child relationships. More efficient than multiple get_location calls."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        with_items: bool = Field(
            default=False,
            description="If true, include items in the tree structure",
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        tree = await client.get_location_tree(token, with_items=params.with_items)
        # Add URLs recursively to all nodes (locations and items)
        for node in tree:
            add_tree_urls(node)
        logger.debug(f"get_location_tree returned {len(tree)} top-level nodes")
        return ToolResult(success=True, data=tree)


@register_tool
@dataclass(frozen=True)
class GetStatisticsByLocationTool:
    """Get item counts grouped by location."""

    name: str = "get_statistics_by_location"
    description: str = (
        "Get item counts grouped by location. Useful for analytics queries like 'which location has the most items?'"
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        pass  # No parameters needed

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        stats = await client.get_statistics_by_location(token)
        logger.debug(f"get_statistics_by_location returned {len(stats)} locations")
        return ToolResult(success=True, data=stats)


@register_tool
@dataclass(frozen=True)
class GetStatisticsByTagTool:
    """Get item counts grouped by tag."""

    name: str = "get_statistics_by_tag"
    description: str = (
        "Get item counts grouped by tag. Useful for analytics queries like 'how many items are tagged Electronics?'"
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        pass  # No parameters needed

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        stats = await client.get_statistics_by_tag(token)
        logger.debug(f"get_statistics_by_tag returned {len(stats)} tags")
        return ToolResult(success=True, data=stats)


# Concurrent chat and MCP scans share slots, never cached inventory or credentials.
_detail_slots: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakValueDictionary()


async def _read_detail(client: HomeboxClient, token: str, key: str) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    slots = _detail_slots.setdefault(loop, asyncio.Semaphore(10))
    async with slots:
        try:
            return await client.get_item(token, key)
        except HomeboxAPIError as exc:
            if exc.context.get("status_code") != 429:
                raise
            await asyncio.sleep(1)
            return await client.get_item(token, key)


@dataclass
class PhysicalScope:
    name: str
    sublocations: int
    inventory: dict[str, dict[str, Any]]
    selected: set[str]


async def physical_scope(client: HomeboxClient, token: str, location_id: str, recursive: bool) -> PhysicalScope:
    from ..homebox.client import HomeboxGateway
    from ..homebox.totals import location_totals

    # The MCP transport is already group-scoped. Bind just the caller's credential.
    class Bound:
        async def get_item(self, key: str) -> dict[str, Any]:
            return await _read_detail(client, token, key)

        def __getattr__(self, name: str) -> Any:
            return partial(getattr(client, name), token)

    placements: dict[str, str | None] = {}
    inventory: dict[str, dict[str, Any]] = {}
    stack = await location_totals(cast(HomeboxGateway, Bound()), placement_map=placements, inventory=inventory)
    while stack:
        row = stack.pop()
        if row["id"] == location_id:
            selected = {location_id}
            children = list(row["children"]) if recursive else []
            while children:
                child = children.pop()
                selected.add(child["id"])
                children.extend(child["children"])
            return PhysicalScope(
                row["name"],
                len(selected) - 1,
                inventory,
                {key for key, target in placements.items() if target in selected},
            )
        stack.extend(row["children"])
    raise ValueError("Unknown location")


@register_tool
@dataclass(frozen=True)
class GetInventoryStatisticsTool:
    name: str = "get_inventory_statistics"
    description: str = (
        "Exact inventory aggregates by exact tags or location including sublocations. "
        "Price totals and averages default to per-unit prices multiplied by quantity. Use per_record for batch prices. "
        "record_count counts entries, unit_count sums copies. Price zero or null means unpriced. "
        "Negative values are reported separately. "
        "For multiple tags use union for combined units and spending. It counts each item ID once. "
        "Use unpriced_limit for unpriced lists, include_priced_items for priced lists and list_limit for other fields."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        tag_name: str | None = None
        tag_names: list[str] | None = Field(default=None, min_length=1, max_length=50)
        location_id: str | None = None
        recursive: bool = True
        archive: Literal["active", "archived", "all"] = "active"
        field: Literal["purchasePrice", "quantity", "manufacturer", "modelNumber", "serialNumber"] = "purchasePrice"
        operation: Literal["count", "sum", "average", "completeness"] = "completeness"
        price_basis: Literal["per_unit", "per_record"] = Field(
            default="per_unit",
            description="Use per_unit for spending and per_record for whole batch prices.",
        )
        batch_item_ids: list[str] = Field(
            default_factory=list,
            max_length=100,
            description="IDs of records priced per batch in a per-unit sum or average. All others stay per unit.",
        )
        unpriced_limit: int | None = Field(default=None, ge=0)
        include_priced_items: bool = False
        list_limit: int = Field(default=0, ge=0)

        @model_validator(mode="after")
        def validate_scope(self):
            if self.batch_item_ids and (
                self.price_basis != "per_unit"
                or self.field != "purchasePrice"
                or self.operation not in {"sum", "average"}
            ):
                raise ValueError("Batch exceptions require a per-unit purchase price sum or average")
            if self.location_id is not None and not self.location_id.strip():
                raise ValueError("Provide a location ID or omit the filter")
            if self.tag_name is not None and self.tag_names is not None:
                raise ValueError("Choose tag_name or tag_names")
            if self.operation in {"sum", "average"} and self.field not in {"purchasePrice", "quantity"}:
                raise ValueError("Only numeric fields support arithmetic")
            if self.field != "purchasePrice" and (self.include_priced_items or self.unpriced_limit is not None):
                raise ValueError("Price lists require purchasePrice")
            return self

    async def execute(self, client: HomeboxClient, token: str, params: Params) -> ToolResult:
        from ..core.config import settings

        names = params.tag_names or ([params.tag_name] if params.tag_name is not None else [])
        tags = await client.list_tags(token) if names else []
        selected = []
        for name in dict.fromkeys(n.strip().casefold() for n in names):
            matches = [t for t in tags if t["name"].strip().casefold() == name]
            if len(matches) != 1:
                return ToolResult(success=False, error="Expected a unique tag. Ask which tag to use.")
            selected.append(matches[0])
        try:
            scope = (
                await physical_scope(client, token, params.location_id, params.recursive)
                if params.location_id
                else None
            )
            # Cache only the requested fields for this authenticated tool call.
            cache: dict[str, dict[str, Any]] = {}
            observed: dict[str, dict[str, Any]] = {}
            results = []
            common_ids: set[str] | None = None
            for tag in selected or [None]:
                rows = await self._read(client, token, params, tag, scope, cache, observed)
                if len(selected) > 1:
                    if common_ids is None:
                        common_ids = {row["id"] for row in rows}
                    else:
                        common_ids.intersection_update(row["id"] for row in rows)
                data = self._summary(rows, params, scope)
                if tag:
                    data.update(tag=tag["name"], tag_url=f"{settings.effective_link_base_url}/items?tags={tag['id']}")
                results.append(data)
            if params.tag_names is None:
                return ToolResult(success=True, data=results[0])
            union = self._summary(list(cache.values()), params, scope)
            shared = {}
            if common_ids is not None:
                common = [row for key, row in cache.items() if key in common_ids]
                sample = [
                    {k: row[k] for k in ("id", "name", "url", "quantity") if k in row}
                    for row in common[: min(params.list_limit or 20, 50)]
                ]
                shared = {
                    "shared_by_all_tags": {
                        "record_count": len(common),
                        "unit_count": self._unit_count(common),
                        "items": sample,
                        "truncated": len(common) > len(sample),
                    }
                }
            return ToolResult(
                success=True,
                data={
                    "tags": results,
                    "union": union,
                    **shared,
                    "unique_total": union["record_count"],
                    "unique_units": union["unit_count"],
                    "unique_priced_units": union.get("priced_units"),
                    "unique_unpriced_units": union.get("unpriced_units"),
                    **{
                        "unique_" + k: union[k] for k in ("with_purchase_price", "without_purchase_price") if k in union
                    },
                },
            )
        except ValueError, KeyError, TypeError, ArithmeticError:
            return ToolResult(success=False, error="Inventory data incomplete or changed. Exact totals unavailable.")

    async def _read(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
        tag: dict[str, Any] | None,
        scope: PhysicalScope | None,
        cache: dict[str, dict[str, Any]],
        observed: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        from ..core.config import settings

        seen: set[str] = set()
        rows = []
        expected = None
        field = params.field

        def observe(row: dict[str, Any], *, summary: bool = False) -> None:
            prior = observed.setdefault(row["id"], {})
            if len(observed) > 100000:
                raise ValueError("Inventory too large")
            values = {k: row[k] for k in ("name", field, "quantity", "locationId", "updatedAt") if k in row}
            if "tags" in row:
                values["tags"] = frozenset(tag["id"] for tag in row["tags"] or [])
            elif "tagIds" in row:
                values["tags"] = frozenset(row["tagIds"] or [])
            if "parent" in row:
                values["parent"] = (row["parent"] or {}).get("id")
            if summary or "archived" in row:
                values["archived"] = bool(row.get("archived"))
            if any(k in prior and v != prior[k] for k, v in values.items()):
                raise ValueError("Conflicting inventory reads")
            prior.update(values)

        snapshot = list(scope.inventory.values()) if scope is not None and tag is None else None
        for page in range(1, 2001):
            options: dict[str, Any] = {"tag_ids": [tag["id"]] if tag else None, "page": page, "page_size": 50}
            if params.archive != "active":
                options["include_archived"] = True
            response = (
                await client.list_items(token, **options)
                if snapshot is None
                else {"items": snapshot[(page - 1) * 50 : page * 50], "total": len(snapshot)}
            )
            if expected is None:
                expected = response["total"]
            if response["total"] != expected or expected > 100000:
                raise ValueError
            batch = []
            for item in response["items"]:
                key = item["id"]
                if key in seen:
                    raise ValueError
                seen.add(key)
                if scope is not None and snapshot is None:
                    observe(scope.inventory[key], summary=True)
                    item = {**scope.inventory[key], **item}
                observe(item, summary=True)
                if scope is not None and key not in scope.selected:
                    continue
                if params.archive != "all" and bool(item.get("archived")) != (params.archive == "archived"):
                    continue
                batch.append(item)
            required = {"name", field}
            if field == "purchasePrice" and params.price_basis == "per_unit" and params.operation in {"sum", "average"}:
                required.add("quantity")
            missing = [r["id"] for r in batch if r["id"] not in cache and not required.issubset(r)]
            details = {}
            for start in range(0, len(missing), 10):
                ids = missing[start : start + 10]
                tasks = [asyncio.create_task(_read_detail(client, token, k)) for k in ids]
                try:
                    answers = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                for key, answer in zip(ids, answers, strict=True):
                    if answer["id"] != key:
                        raise ValueError
                    observe(answer)
                    details[key] = answer
            for item in batch:
                key = item["id"]
                if key not in cache:
                    row = {**item, **details.get(key, {})}
                    cache[key] = {
                        "id": key,
                        "name": row["name"],
                        "url": f"{settings.effective_link_base_url}/item/{key}",
                        field: row[field],
                        **({"quantity": row["quantity"]} if "quantity" in row else {}),
                    }
                rows.append(cache[key])
            if len(seen) == expected:
                return rows
            if len(seen) > expected or not response["items"]:
                break
        raise ValueError

    @staticmethod
    def _units(row: dict[str, Any]) -> Decimal:
        units = Decimal(str(row["quantity"]))
        if not units.is_finite() or units < 0:
            raise ValueError("Invalid quantity")
        return units

    @classmethod
    def _unit_count(cls, rows: list[dict[str, Any]]) -> float | None:
        # A partial sum would make incomplete summaries look authoritative.
        if any(r.get("quantity") is None for r in rows):
            return None
        return float(sum((cls._units(r) for r in rows), Decimal(0)))

    @classmethod
    def _summary(cls, rows: list[dict[str, Any]], params: Params, scope: PhysicalScope | None = None) -> dict[str, Any]:
        field = params.field
        ordered = sorted(rows, key=lambda row: (row["name"].casefold(), row["id"]))
        present = [r for r in ordered if r[field] is not None and str(r[field]).strip()]
        data: dict[str, Any] = {
            "field": field,
            "total": len(rows),
            "record_count": len(rows),
            "unit_count": cls._unit_count(rows),
            "archive": params.archive,
            "operation": params.operation,
        }
        if scope is not None:
            data.update(
                location_id=params.location_id,
                location_name=scope.name,
                recursive=params.recursive,
                sublocations_included=scope.sublocations,
            )
        if field in {"purchasePrice", "quantity"}:
            values = [Decimal(str(r[field])) for r in present]
            if any(not v.is_finite() for v in values):
                raise ValueError
            if field == "purchasePrice":
                missing = [r for r in ordered if r[field] is None or Decimal(str(r[field])) == 0]
                present = [r for r in present if Decimal(str(r[field])) != 0]
                # Bound the combined tag/union response as well as each list.
                cap = 100 // (len(params.tag_names) + 1) if params.tag_names else 100
                requested = params.unpriced_limit
                if requested is None:
                    requested = 50 if params.operation == "completeness" and not params.tag_names else 0
                shown = missing[: min(cap, requested)]
                data.update(
                    priced_units=cls._unit_count(present),
                    unpriced_units=cls._unit_count(missing),
                    with_purchase_price=len(present),
                    without_purchase_price=len(missing),
                    positive=sum(v > 0 for v in values),
                    negative=sum(v < 0 for v in values),
                    zero=sum(v == 0 for v in values),
                    unpriced_items=shown,
                    unpriced_items_returned=len(shown),
                    unpriced_items_truncated=len(shown) < len(missing),
                    note=(
                        "Homebox may report missing prices as zero. Zero and null count as unpriced. "
                        "Exclude confirmed gifts from the number still needing a price."
                    ),
                )
                if len(shown) < len(missing):
                    data["note"] += (
                        " For a follow-up asking which items are unpriced, call get_inventory_statistics again"
                        " with the same filters and a positive unpriced_limit. list_items cannot filter by price."
                    )
                values = [value for value in values if value != 0]
                if params.include_priced_items:
                    data["priced_items"] = present[: min(cap, params.list_limit or 50)]
                    data["priced_items_truncated"] = len(data["priced_items"]) < len(present)
            if params.operation in {"sum", "average"}:
                weighted = field == "purchasePrice" and params.price_basis == "per_unit"
                exceptions = set(params.batch_item_ids)
                weights = [cls._units(r) if weighted else Decimal(1) for r in present]
                denominator = sum(weights, Decimal(0))
                if weighted and (exceptions or any(weight > 1 for weight in weights)):
                    data["batch_items_applied"] = [r["id"] for r in present if r["id"] in exceptions]
                    data["pricing_check"] = (
                        "This calculation does not inspect notes. For a specific multi-unit purchase first check "
                        "get_item. If a known whole-pack record from this conversation is in scope but missing "
                        "from batch_items_applied, recalculate with its ID in batch_item_ids before answering."
                    )
                total = sum(
                    (
                        v if w and r["id"] in exceptions else v * w
                        for r, v, w in zip(present, values, weights, strict=True)
                    ),
                    Decimal(0),
                )
                average = float(total / denominator) if denominator else None
                data.update(
                    denominator=float(denominator),
                    quantity_weighted=weighted,
                    value=float(total) if params.operation == "sum" else average,
                )
                if field == "purchasePrice":
                    data["denominator_basis"] = "priced_units" if weighted else "with_purchase_price"
                    data.update(
                        price_basis=params.price_basis,
                        total_spend=float(total),
                        current_purchase_cost=float(total),
                        average_price=average,
                        cost_scope="Current stock cost. Historical spending and market value are unknown.",
                    )
        data.update(present=len(present), missing=len(rows) - len(present))
        if params.list_limit and not params.include_priced_items:
            limit = 100 // (len(params.tag_names) + 1) if params.tag_names else 100
            data["items"] = ordered[: min(limit, params.list_limit)]
            data["items_truncated"] = len(data["items"]) < len(ordered)
        return data


@register_tool
@dataclass(frozen=True)
class GetItemPathTool:
    """Get the full hierarchical path of an item."""

    name: str = "get_item_path"
    description: str = (
        "Get the full containment path of an item from the root. Path elements may be locations "
        "or containing items; use get_item for the item's resolved physical location."
    )
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        path = await client.get_item_path(token, params.item_id)
        logger.debug(f"get_item_path for {params.item_id} returned {len(path)} path elements")
        return ToolResult(success=True, data=path)


@register_tool
@dataclass(frozen=True)
class GetAttachmentTool:
    """Get an attachment's content by ID."""

    name: str = "get_attachment"
    description: str = "Get an attachment's content by ID (returns base64 encoded content)"
    permission: ToolPermission = ToolPermission.READ

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item the attachment belongs to")
        attachment_id: str = Field(description="ID of the attachment to fetch")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        try:
            content_bytes, content_type = await client.get_attachment(token, params.item_id, params.attachment_id)
            # Encode bytes as base64 for JSON transport
            encoded = base64.b64encode(content_bytes).decode("utf-8")
            logger.debug(f"get_attachment fetched {len(content_bytes)} bytes")
            return ToolResult(
                success=True,
                data={
                    "content_base64": encoded,
                    "content_type": content_type,
                    "size_bytes": len(content_bytes),
                },
            )
        except FileNotFoundError:
            return ToolResult(success=False, error="Attachment not found")


# =============================================================================
# WRITE TOOLS
# =============================================================================


@register_tool
@dataclass(frozen=True)
class CreateItemTool:
    """Create a new item in Homebox."""

    name: str = "create_item"
    description: str = (
        "Create an item with optional extended fields. Use purchase_price per inventory unit. "
        "If extended fields fail, update the created item instead of creating it again."
    )
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        name: str = Field(description="Name of the item")
        location_id: str = Field(description="ID of the location to place the item")
        description: str = Field(default="", description="Optional description")
        quantity: int = Field(default=1, ge=1, description="Quantity of the item (default: 1)")
        purchase_price: float | None = Field(
            default=None, ge=0, allow_inf_nan=False, description="Purchase price per inventory unit"
        )
        notes: str | None = None
        manufacturer: str | None = None
        model_number: str | None = None
        serial_number: str | None = None
        purchase_from: str | None = None
        tag_ids: list[str] | None = Field(
            default=None,
            description="Optional list of tag IDs to apply",
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        from ..homebox.models import ItemCreate

        item_data = ItemCreate(
            name=params.name,
            parent_id=params.location_id,
            description=params.description,
            quantity=params.quantity,
            tag_ids=params.tag_ids or [],
        )
        result = await client.create_item(token, item_data)
        extended = params.model_dump(
            include={"notes", "manufacturer", "model_number", "serial_number", "purchase_from", "purchase_price"},
            exclude_none=True,
        )
        if extended:
            # The POST has committed. Never invite a second creation after a failed PUT.
            try:
                update = UpdateItemTool.Params(item_id=result["id"], **extended)
                return await UpdateItemTool().execute(client, token, update)
            except Exception as exc:
                logger.warning("Item created but extended fields unconfirmed ({})", type(exc).__name__)
                return ToolResult(
                    success=True,
                    data=result,
                    metadata={"warning": "Item created. Check the item to confirm which extended fields were saved."},
                )
        logger.info("create_item succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class UpdateItemTool:
    """Update an existing item."""

    name: str = "update_item"
    description: str = (
        "Update an existing item. Automatically fetches current values, so do NOT call "
        "get_item first. Only provide fields you want to change. For tag_ids, pass the "
        "complete list of tag IDs (existing + new) since it replaces all tags. "
        "IMPORTANT: You MUST explain the reason for this update in the message content "
        "BEFORE calling this tool."
    )
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item to update")
        name: str | None = Field(default=None, description="Optional new name")
        description: str | None = Field(default=None, description="Optional new description")
        location_id: str | None = Field(
            default=None,
            description=(
                "Move the item directly into this location, taking it out of any parent item, even when it is "
                "already in that location. Omit unless the item should move. "
                "Cannot be combined with parent_id or clear_parent."
            ),
        )
        quantity: int | None = Field(default=None, ge=1, description="Optional new quantity")
        purchase_price: float | None = Field(
            default=None, ge=0, alias="purchasePrice", description="Purchase price per individual inventory unit"
        )
        tag_ids: list[str] | None = Field(
            default=None,
            description=(
                "Complete list of tag IDs for the item. To ADD a tag, include all "
                "existing tag IDs plus the new one. To REMOVE a tag, omit it from "
                "the list. Pass null/omit to keep tags unchanged."
            ),
        )
        notes: str | None = Field(default=None, description="Optional new notes text")
        insured: bool | None = Field(default=None, description="Optional insurance status")
        archived: bool | None = Field(default=None, description="Optional archive status")
        manufacturer: str | None = Field(default=None, description="Optional new manufacturer")
        model_number: str | None = Field(default=None, alias="modelNumber", description="Optional new model number")
        serial_number: str | None = Field(default=None, alias="serialNumber", description="Optional new serial number")
        purchase_from: str | None = Field(
            default=None, alias="purchaseFrom", description="Optional new purchase location"
        )
        parent_id: str | None = Field(
            default=None,
            description=(
                "Parent item to nest under. A new parent uses the parent-chain location unless "
                "location_override_id is also supplied; the current parent preserves the existing override. "
                "Cannot be combined with location_id or clear_parent."
            ),
        )
        clear_parent: bool = Field(
            default=False,
            description=(
                "Remove the parent and any physical-location override, leaving a top-level item with no location. "
                "Cannot be combined with parent_id or location_id."
            ),
        )

        location_override_id: str | None = Field(
            default=None,
            description=(
                "Physical location override; keeps the parent item. May combine with parent_id to set both. "
                "Conflicts with location_id, clear_parent and clear_location_override. Requires Homebox 0.27+."
            ),
        )
        clear_location_override: bool = Field(
            default=False,
            strict=True,
            description=(
                "Use parent-chain location; clear only the physical location override. May combine with parent_id. "
                "Conflicts with location_id, clear_parent and location_override_id. Requires Homebox 0.27+."
            ),
        )

        @field_validator("location_id", "parent_id", "location_override_id", mode="before")
        @classmethod
        def _blank_means_unchanged(cls, value: object) -> object:
            # A cleared editor in the approval UI submits "" rather than omitting the field.
            return (value.strip() or None) if isinstance(value, str) else value

        @model_validator(mode="after")
        def _one_placement_change(self) -> UpdateItemTool.Params:
            validate_placement_changes(
                parent_id=self.parent_id,
                location_id=self.location_id,
                clear_parent=self.clear_parent,
                location_override_id=self.location_override_id,
                clear_location_override=self.clear_location_override,
            )
            return self

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        # Homebox replaces the whole item, so start from everything it already has
        current = await client.get_item(token, params.item_id)
        await preflight_item_placement(
            current,
            item_id=params.item_id,
            get_entity=lambda entity_id: client.get_item(token, entity_id),
            get_version=lambda: client.get_version(token),
            parent_id=params.parent_id,
            location_id=params.location_id,
            clear_parent=params.clear_parent,
            location_override_id=params.location_override_id,
            clear_location_override=params.clear_location_override,
        )
        update_data = item_update_payload(
            current,
            parent_id=params.parent_id,
            location_id=params.location_id,
            clear_parent=params.clear_parent,
            location_override_id=params.location_override_id,
            clear_location_override=params.clear_location_override,
        )
        update_data["id"] = params.item_id

        changes = {
            "name": params.name,
            "description": params.description,
            "quantity": params.quantity,
            "insured": params.insured,
            "archived": params.archived,
            "notes": params.notes,
            "manufacturer": params.manufacturer,
            "modelNumber": params.model_number,
            "serialNumber": params.serial_number,
            "purchaseFrom": params.purchase_from,
            "purchasePrice": params.purchase_price,
            "tagIds": params.tag_ids,
        }
        update_data.update({key: value for key, value in changes.items() if value is not None})

        result = await client.update_item(token, params.item_id, update_data)
        logger.info("update_item succeeded")
        metadata = {}
        before, after = current.get("quantity"), result.get("quantity")
        if params.quantity is not None and isinstance(before, int | float) and isinstance(after, int | float):
            metadata["quantity_change"] = {"before": before, "saved": after, "unit_delta": after - before}
        return ToolResult(success=True, data=result, metadata=metadata or None)


@register_tool
@dataclass(frozen=True)
class CreateLocationTool:
    """Create a new location in Homebox."""

    name: str = "create_location"
    description: str = "Create a new location in Homebox"
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        name: str = Field(description="Name of the location")
        description: str = Field(default="", description="Optional description")
        parent_id: str | None = Field(
            default=None,
            description="Optional parent location ID for nesting",
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        result = await client.create_location(
            token,
            name=params.name,
            description=params.description,
            parent_id=params.parent_id,
        )
        logger.info("create_location succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class CreateTagTool:
    """Create a new tag in Homebox."""

    name: str = "create_tag"
    description: str = "Create a new tag in Homebox"
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        name: str = Field(description="Name of the tag")
        description: str = Field(default="", description="Optional description")
        color: str = Field(default="", description="Optional color for the tag")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        result = await client.create_tag(
            token,
            name=params.name,
            description=params.description,
            color=params.color,
        )
        logger.info("create_tag succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class UpdateLocationTool:
    """Update an existing location."""

    name: str = "update_location"
    description: str = "Update an existing location's name, description, or parent"
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        location_id: str = Field(description="ID of the location to update")
        name: str | None = Field(default=None, description="Optional new name")
        description: str | None = Field(default=None, description="Optional new description")
        parent_id: str | None = Field(
            default=None,
            description="New parent location ID (use with clear_parent=False)",
        )
        clear_parent: bool = Field(
            default=False,
            description="If true, remove parent to make this a top-level location",
        )

        @field_validator("parent_id", mode="before")
        @classmethod
        def _blank_means_unchanged(cls, value: object) -> object:
            # A cleared editor in the approval UI submits "" rather than omitting the field.
            return None if value == "" else value

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        # First get the current location to preserve fields
        current = await client.get_location(token, params.location_id)

        # Determine parent_id based on clear_parent flag and provided value
        if params.clear_parent:
            resolved_parent_id = None
        elif params.parent_id is not None:
            resolved_parent_id = params.parent_id
        else:
            resolved_parent_id = (current.get("parent") or {}).get("id")

        result = await client.update_location(
            token,
            location_id=params.location_id,
            name=params.name if params.name is not None else current.get("name", ""),
            description=(params.description if params.description is not None else current.get("description", "")),
            parent_id=resolved_parent_id,
        )
        logger.info("update_location succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class UpdateTagTool:
    """Update an existing tag."""

    name: str = "update_tag"
    description: str = "Update an existing tag's name, description, or color"
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        tag_id: str = Field(description="ID of the tag to update")
        name: str | None = Field(default=None, description="Optional new name")
        description: str | None = Field(default=None, description="Optional new description")
        color: str | None = Field(default=None, description="Optional new color")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        # Get the current tag to preserve fields not being updated
        current = await client.get_tag(token, params.tag_id)

        result = await client.update_tag(
            token,
            tag_id=params.tag_id,
            name=params.name if params.name is not None else current.get("name", ""),
            description=(params.description if params.description is not None else current.get("description", "")),
            color=params.color if params.color is not None else current.get("color", ""),
        )
        logger.info("update_tag succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class UploadAttachmentTool:
    """Upload an attachment to an item."""

    name: str = "upload_attachment"
    description: str = "Upload an attachment to an item"
    permission: ToolPermission = ToolPermission.WRITE

    # Maximum base64 payload size: 10MB encoded ≈ 7.5MB decoded file
    MAX_BASE64_SIZE = 10 * 1024 * 1024

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item to attach to")
        file_base64: str = Field(
            max_length=10 * 1024 * 1024,  # 10MB base64 ≈ 7.5MB file
            description="File content as base64 encoded string (max 10MB)",
        )
        filename: str = Field(description="Name for the uploaded file")
        mime_type: str = Field(
            default="image/jpeg",
            description="MIME type of the file (default: image/jpeg)",
        )
        attachment_type: str = Field(
            default="photo",
            description="Type of attachment: 'photo', 'manual', 'warranty', etc.",
        )

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        try:
            file_bytes = base64.b64decode(params.file_base64)
        except binascii.Error as e:
            logger.error(f"upload_attachment invalid base64: {e}")
            return ToolResult(success=False, error=f"Invalid base64 encoding: {e}")

        result = await client.upload_attachment(
            token,
            item_id=params.item_id,
            file_bytes=file_bytes,
            filename=params.filename,
            mime_type=params.mime_type,
            attachment_type=params.attachment_type,
        )
        logger.info("upload_attachment succeeded")
        return ToolResult(success=True, data=result)


@register_tool
@dataclass(frozen=True)
class EnsureAssetIdsTool:
    """Ensure all items have asset IDs assigned."""

    name: str = "ensure_asset_ids"
    description: str = (
        "Ensure all items have asset IDs assigned. Assigns sequential asset IDs "
        "to all items that don't currently have one. Idempotent - existing IDs are not affected."
    )
    permission: ToolPermission = ToolPermission.WRITE

    class Params(ToolParams):
        pass  # No parameters needed

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        count = await client.ensure_asset_ids(token)
        logger.info(f"ensure_asset_ids assigned IDs to {count} items")
        return ToolResult(success=True, data={"items_updated": count})


# =============================================================================
# DESTRUCTIVE TOOLS
# =============================================================================


@register_tool
@dataclass(frozen=True)
class DeleteItemTool:
    """Delete an item from Homebox."""

    name: str = "delete_item"
    description: str = "Delete an item from Homebox. This action cannot be undone."
    permission: ToolPermission = ToolPermission.DESTRUCTIVE

    class Params(ToolParams):
        item_id: str = Field(description="ID of the item to delete")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        await client.delete_item(token, params.item_id)
        logger.info("delete_item succeeded")
        return ToolResult(success=True, data={"deleted_id": params.item_id})


@register_tool
@dataclass(frozen=True)
class DeleteTagTool:
    """Delete a tag from Homebox."""

    name: str = "delete_tag"
    description: str = "Delete a tag from Homebox. This action cannot be undone."
    permission: ToolPermission = ToolPermission.DESTRUCTIVE

    class Params(ToolParams):
        tag_id: str = Field(description="ID of the tag to delete")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        await client.delete_tag(token, params.tag_id)
        logger.info("delete_tag succeeded")
        return ToolResult(success=True, data={"deleted_id": params.tag_id})


@register_tool
@dataclass(frozen=True)
class DeleteLocationTool:
    """Delete a location from Homebox."""

    name: str = "delete_location"
    description: str = "Delete a location from Homebox. This action cannot be undone."
    permission: ToolPermission = ToolPermission.DESTRUCTIVE

    class Params(ToolParams):
        location_id: str = Field(description="ID of the location to delete")

    async def execute(
        self,
        client: HomeboxClient,
        token: str,
        params: Params,
    ) -> ToolResult:
        await client.delete_location(token, params.location_id)
        logger.info("delete_location succeeded")
        return ToolResult(success=True, data={"deleted_id": params.location_id})
