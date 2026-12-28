"""The curated inventory reader, in deterministic discovery order."""

from typing import Any

from pydantic import BaseModel, ConfigDict

from ..homebox.client import HomeboxGateway
from ..inventory import batch as b
from ..inventory import commands as c
from ..inventory import explore as e
from ..inventory import queries as q
from ..inventory.analytics import analyze
from ..inventory.dispatch import Permission, Query
from ..inventory.statistics import InventoryStatistics, StatisticsParams
from .catalog import Exposure, inventory_tool


class StatisticsResult(BaseModel):
    """A single aggregate or a group of per-tag aggregates with a deduplicated union."""

    model_config = ConfigDict(extra="allow")
    record_count: int | None = None
    tags: list[dict[str, Any]] | None = None
    union: dict[str, Any] | None = None


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def list_items(gateway: HomeboxGateway, params: q.Items) -> q.Page:
    """Search inventory by text, location and tags. Use get_item for detail and get_inventory_statistics for totals."""
    return await q.items(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def get_item(gateway: HomeboxGateway, params: q.Item) -> q.ItemDetail:
    """Get one item by item_id or asset_id, including notes, serial number, containment path and physical location."""
    return await q.item(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def list_locations(gateway: HomeboxGateway, params: q.Locations) -> q.Page:
    """List location IDs and paths. Filter by exact name or parent_id. Use recursive for descendants."""
    return await q.locations(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def get_location(gateway: HomeboxGateway, params: q.Location) -> q.LocationDetail:
    """Get one location's description and containment path by location_id."""
    return await q.location(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def list_tags(gateway: HomeboxGateway, params: q.Tags) -> q.Page:
    """List tag IDs and hierarchy paths. An exact name filter can return multiple candidates."""
    return await q.tags(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH, timeout=300, scan=True)
async def get_inventory_statistics(gateway: HomeboxGateway, params: StatisticsParams) -> StatisticsResult:
    """Compute exact totals and completeness by tag or location. Use union for overlapping tags.
    record_count counts entries and unit_count sums copies. Zero and null prices are unpriced.
    Prices default to per unit. Use per_record for batch prices. Scans may take up to 300 seconds.
    """
    return StatisticsResult.model_validate(await InventoryStatistics().execute(gateway, params))


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH)
async def list_attachments(gateway: HomeboxGateway, params: q.Attachments) -> q.Page:
    """List attachment metadata by item_id. File contents, download links and external URLs are unavailable."""
    return await q.attachments(gateway, params)


class Dashboard(BaseModel):
    totalItems: int
    totalLocations: int
    totalTags: int
    totalItemPrice: float
    totalWithWarranty: int
    totalUsers: int


@inventory_tool(permission=Permission.READ, exposure=Exposure.CHAT_ONLY)
async def get_statistics(gateway: HomeboxGateway, params: Query) -> Dashboard:
    """Read dashboard counts including warranties and users. Use get_inventory_statistics for filtered totals."""
    return Dashboard.model_validate(await gateway.get_statistics())


@list_items.external
async def search(gateway: HomeboxGateway, params: e.Search) -> q.Page:
    """Find items using text, photo, tag IDs, item types and exact custom field filters. Location includes
    nested items and defaults to all sublocations. Use select for compact summaries including createdAt
    and updatedAt. A null location does not mean unlocated. Select physicalLocationId to resolve it.
    Use structural_parent_id for direct children regardless of override
    and get_inventory_statistics for exact totals. Repeat all filters and select on continuation."""
    return await e.search(gateway, params)


@list_locations.external
async def location_search(gateway: HomeboxGateway, params: e.LocationSearch) -> q.Page:
    """List location IDs and paths. Use root_only for top-level locations or parent_id for children.
    Use recursive with parent_id for descendants. Name matches exactly."""
    return await e.locations(gateway, params)


@get_item.external
async def detail(gateway: HomeboxGateway, params: q.Item) -> e.Detail:
    """Read one item by item_id or asset_id, including revision, typed field IDs, warranty, purchase and sale
    details. Path follows structural parents. A related tag rename can invalidate the revision."""
    return await e.detail(gateway, params)


@get_inventory_statistics.external
async def totals(gateway: HomeboxGateway, params: e.Totals) -> StatisticsResult:
    """Exact aggregates. Default purchase-price completeness includes up to 50 examples.
    Use compact=true for record and unit counts. Evidence truncation never truncates totals.
    Use metrics for combined presence counts, group_by for calendar counts, inclusive YYYY-MM-DD bounds.
    Date and metrics queries omit examples. Detail metrics can scan every match. tag_names returns a union.
    Prices default to per unit. Zero prices are unpriced."""
    filters = await params.predicates(gateway)
    if params.analytical():
        return StatisticsResult.model_validate(await analyze(gateway, params, filters))
    return StatisticsResult.model_validate(
        await InventoryStatistics().execute(
            gateway, params, filters=filters, structural_parent_id=params.structural_parent_id
        )
    )


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY)
async def get_tag(gateway: HomeboxGateway, params: e.Tag) -> e.TagDetail:
    """Get a tag by ID with its hierarchy, icon and revision for edits."""
    return await e.tag(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY)
async def list_entity_types(gateway: HomeboxGateway, params: q.Paged) -> q.Page:
    """Discover entity type IDs. Only non-location types are valid item filters and item creation targets."""
    pos = params.position(gateway)
    rows = [
        {k: t.get(k) for k in ("id", "name", "isLocation", "icon", "defaultTemplateId")}
        for t in await gateway.list_entity_types()
    ]
    return q.local_page(params, pos, rows)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True)
async def list_custom_fields(gateway: HomeboxGateway, params: q.Paged) -> q.Page:
    """Discover custom field names in this collection. Use get_item for typed values and field IDs."""
    pos = params.position(gateway)
    return q.local_page(params, pos, [{"name": x} for x in sorted(set(await gateway.list_field_names()))])


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True)
async def list_custom_field_values(gateway: HomeboxGateway, params: e.Values) -> q.Page:
    """Discover distinct text values for one exact field name. Numeric and boolean values require get_item."""
    pos = params.position(gateway)
    return q.local_page(params, pos, [{"value": x} for x in sorted(set(await gateway.list_field_values(params.field)))])


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True)
async def get_inventory_tree(gateway: HomeboxGateway, params: q.Paged) -> q.Page:
    """Page through the full hierarchy including archived and unlocated items. Join parent_id edges across
    pages. physical_location_id tracks actual placement independently."""
    return await e.tree(gateway, params)


@list_attachments.external
async def metadata(gateway: HomeboxGateway, params: q.Attachments) -> q.Page:
    """List IDs, names and primary status. mime_type is stored metadata and size may be absent.
    get_attachment reports detected type and size on download. Uploads require upload_attachment."""
    return await q.attachments(gateway, params, extended=True)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True)
async def get_items(gateway: HomeboxGateway, params: b.Batch) -> b.BatchPage:
    """Read up to 50 explicit item IDs in input order. Use list_items for summary fields.
    Read selected values under rows[].item (e.g. rows[0].item.manufacturer) or request presence flags.
    Paths cost another read per item. Inspect each status,
    unavailable_fields and continuation. Repeat identical arguments to resume."""
    return await b.batch(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True, timeout=300)
async def get_delete_dependencies(gateway: HomeboxGateway, params: c.DependencyQuery) -> c.DependencyPreview:
    """Preview deletion effects including archived items. Counts are complete, IDs capped at 100 per relationship.
    Tag assignments include descendant matches. Pass revision as expected_revision. No lock is held after preview.
    Deletion repeats the checks and may require operator verification."""
    return await c.preview(gateway, params)


QUERIES = (
    get_statistics,
    search,
    detail,
    location_search,
    get_location,
    list_tags,
    totals,
    metadata,
    get_tag,
    list_entity_types,
    list_custom_fields,
    list_custom_field_values,
    get_inventory_tree,
    get_items,
    get_delete_dependencies,
)
