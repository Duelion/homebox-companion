"""Resolve item placement without inheriting a container's physical override."""

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

from .client import HomeboxGateway

Row = dict[str, Any]
LIMIT = 100_000
DETAIL_LIMIT = 20


def _parent(row: Row) -> str | None:
    parent = row.get("parent")
    return parent["id"] if parent is not None else row.get("parentId")


def observation(row: Row) -> Row:
    """Comparable fields shared by Homebox list and detail representations."""
    fields = (
        "id",
        "name",
        "updatedAt",
        "createdAt",
        "quantity",
        "archived",
        "assetId",
        "description",
        "locationId",
        "purchasePrice",
        "soldDate",
        "insured",
        "imageId",
    )
    values = {k: row[k] for k in fields if k in row}
    if "parent" in row or "parentId" in row:
        values["parent"] = _parent(row)
    if "tags" in row:
        values["tags"] = frozenset(tag["id"] for tag in row["tags"] or [])
    elif "tagIds" in row:
        values["tags"] = frozenset(row["tagIds"] or [])
    return values


def verify_observations(first: Row, second: Row) -> None:
    if first is second:
        return
    a, b = observation(first), observation(second)
    if any(a[k] != b[k] for k in a.keys() & b.keys()):
        raise ValueError("Conflicting inventory reads")


def _order(parents: dict[str, str | None]) -> list[str]:
    """Parents first, including disconnected components. Each edge is visited once."""
    done: set[str] = set()
    order = []
    for start in parents:
        key: str | None = start
        path: dict[str, None] = {}
        while key is not None and key not in done:
            if not key or key in path or key not in parents:
                raise ValueError("Invalid parent chain")
            path[key] = None
            key = parents[key]
        done.update(path)
        order.extend(reversed(path))
    return order


def _placements(tree: list[Row], locations: set[str], parents: dict[str, str | None]) -> dict[str, str | None]:
    stack: list[tuple[Row, str | None]] = [(node, None) for node in tree]
    result: dict[str, str | None] = {}
    while stack:
        node, parent = stack.pop()
        key = node["id"]
        if key in result or key not in parents or node["type"] != ("location" if key in locations else "item"):
            raise ValueError("Unexpected placement tree entry")
        # Deleting a container can leave a parentless item with a physical override.
        # A changed direct location still means the two reads disagree.
        if parent != parents[key] and (key in locations or parent not in locations or parents[key] in locations):
            raise ValueError("Inconsistent placement")
        result[key] = parent
        stack.extend((child, key) for child in node.get("children") or [])
    return result


async def inventory_pages(
    gateway: HomeboxGateway, *, filters: Row | None = None, include_archived: bool = True
) -> AsyncIterator[list[Row]]:
    seen: set[str] = set()
    total = None
    options = {"filters": filters} if filters else {}
    for page in range(1, 1001):
        data = await gateway.list_items(page=page, page_size=1000, include_archived=include_archived, **options)
        if total is None:
            total = data["total"]
        if total != data["total"] or not 0 <= total <= LIMIT:
            break
        for row in data["items"]:
            if not row.get("id") or row["id"] in seen:
                raise ValueError("Missing or duplicate inventory rows")
            seen.add(row["id"])
        if len(seen) > total:
            break
        yield data["items"]
        if len(seen) == total:
            return
        if not data["items"]:
            break
    raise ValueError("Incomplete inventory")


async def inventory_rows(
    gateway: HomeboxGateway, *, filters: Row | None = None, include_archived: bool = True
) -> list[Row]:
    return [
        row
        async for page in inventory_pages(gateway, filters=filters, include_archived=include_archived)
        for row in page
    ]


async def location_totals(
    gateway: HomeboxGateway,
    *,
    placement_map: dict[str, str | None] | None = None,
    inventory: dict[str, Row] | None = None,
) -> list[Row]:
    locations = await gateway.list_locations(include_archived=True)
    items = await inventory_rows(gateway)
    parents = {row["id"]: _parent(row) for row in locations + items}
    if len(parents) != len(locations) + len(items) or len(parents) > LIMIT:
        raise ValueError("Duplicate IDs or inventory too large")
    order = _order(parents)
    if inventory is not None:
        inventory.update((item["id"], item) for item in items)
    nodes: dict[str, Row] = {
        row["id"]: {
            "id": row["id"],
            "name": row["name"],
            "type": "location",
            "children": [],
            "totalItemCount": 0,
            "totalItemQuantity": Decimal(0),
        }
        for row in locations
    }
    roots = []
    structural: dict[str | None, str | None] = {None: None}
    depth: dict[str | None, int] = {None: 0}
    for key in order:
        parent = parents[key]
        if key in nodes:
            depth[key] = depth[parent] + 1
            if depth[key] > 128:
                raise ValueError("Location nesting limit exceeded")
            (roots if parent is None else nodes[parent]["children"]).append(nodes[key])
            structural[key] = key
        else:
            structural[key] = structural[parent]
    placement = _placements(await gateway.get_location_tree(with_items=True), set(nodes), parents)
    # A nested item moved between reads looks like a physical override.
    # For many overrides, check the structural snapshot again in pages instead
    # of issuing a detail request per item. Only missing rows still need details.
    relevant = [row for row in items if placement_map is not None or not row.get("archived")]
    # Unplaced roots are absent from the location tree. Preserve roots that
    # are explicitly present under a location and verify their override below.
    for row in relevant:
        if parents[row["id"]] is None:
            placement.setdefault(row["id"], None)
    missing = sum(row["id"] not in placement for row in relevant)
    if missing > DETAIL_LIMIT:
        raise ValueError("Too many unresolved placements")
    overrides = sum(row["id"] in placement and placement[row["id"]] != parents[row["id"]] for row in relevant)
    bulk_check = missing + overrides > DETAIL_LIMIT
    if bulk_check:
        before = {row["id"]: row for row in items}
        async for page in inventory_pages(gateway):
            for row in page:
                prior = before.pop(row["id"], None)
                if prior is None or _parent(prior) != _parent(row) or prior.get("updatedAt") != row.get("updatedAt"):
                    raise ValueError("Placement changed during calculation")
                verify_observations(prior, row)
        if before:
            raise ValueError("Placement changed during calculation")
    for item in relevant:
        key = item["id"]
        if key not in placement or (placement[key] != parents[key] and (not bulk_check or parents[key] is None)):
            detail = await gateway.get_item(key)
            verify_observations(item, detail)
            if detail["id"] != key or _parent(detail) != parents[key]:
                raise ValueError("Placement changed during calculation")
            override = detail.get("locationId")
            if key in placement and placement[key] != override:
                raise ValueError("Placement changed during calculation")
            if override and override != parents[key] and (override not in nodes or parents[key] in nodes):
                raise ValueError("Inconsistent placement")
            placement[key] = override or parents[key]
        # Only the item's own immediate parent may reflect an override.
        target = structural[placement[key]]
        if placement_map is not None:
            placement_map[key] = target
        if target is not None and not item.get("archived"):
            nodes[target]["totalItemCount"] += 1
            nodes[target]["totalItemQuantity"] += Decimal(str(item["quantity"]))
    for key in reversed(order):
        parent = parents[key]
        if key in nodes and parent is not None:
            for field in ("totalItemCount", "totalItemQuantity"):
                nodes[parent][field] += nodes[key][field]
    for node in nodes.values():
        node["totalItemQuantity"] = float(node["totalItemQuantity"])
    return roots
