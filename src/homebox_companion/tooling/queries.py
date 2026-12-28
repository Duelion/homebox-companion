"""The curated inventory reader, in deterministic discovery order."""

from typing import Any

from pydantic import BaseModel, ConfigDict

from ..homebox.client import HomeboxGateway
from ..inventory import queries as q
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


@inventory_tool(permission=Permission.READ, exposure=Exposure.BOTH, timeout=300)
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


QUERIES = (
    get_statistics,
    list_items,
    get_item,
    list_locations,
    get_location,
    list_tags,
    get_inventory_statistics,
    list_attachments,
)
