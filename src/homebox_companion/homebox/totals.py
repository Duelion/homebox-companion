"""Resolve item placement without inheriting a container's physical override."""

from decimal import Decimal
from typing import Any

from .client import HomeboxGateway

Row = dict[str, Any]
LIMIT = 100_000
DETAIL_LIMIT = 20


def _parent(row: Row) -> str | None:
    parent = row.get("parent")
    return parent["id"] if parent is not None else None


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
        # Only an item inside another item can have a physical override.
        # A changed direct location means the two reads disagree.
        if parent != parents[key] and (
            key in locations or parent not in locations or parents[key] is None or parents[key] in locations
        ):
            raise ValueError("Inconsistent placement")
        result[key] = parent
        stack.extend((child, key) for child in node.get("children") or [])
    return result


async def inventory_rows(
    gateway: HomeboxGateway, *, filters: Row | None = None, include_archived: bool = True
) -> list[Row]:
    rows: list[Row] = []
    total = None
    options = {"filters": filters} if filters else {}
    for page in range(1, 1001):
        data = await gateway.list_items(page=page, page_size=1000, include_archived=include_archived, **options)
        if total is None:
            total = data["total"]
        if total != data["total"] or total > LIMIT:
            break
        rows.extend(data["items"])
        if len(rows) == total:
            if len({r["id"] for r in rows}) != total:
                raise ValueError("Duplicate inventory rows")
            return rows
        if not data["items"] or len(rows) > total:
            break
    raise ValueError("Incomplete inventory")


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
    # The tree starts at locations. Top-level items cannot hold an override,
    # so their absence is expected and needs no per-item detail request.
    for row in relevant:
        if parents[row["id"]] is None:
            placement.setdefault(row["id"], None)
    missing = sum(row["id"] not in placement for row in relevant)
    if missing > DETAIL_LIMIT:
        raise ValueError("Too many unresolved placements")
    overrides = sum(row["id"] in placement and placement[row["id"]] != parents[row["id"]] for row in relevant)
    bulk_check = missing + overrides > DETAIL_LIMIT
    if bulk_check:
        before = {row["id"]: (_parent(row), row.get("updatedAt")) for row in items}
        after = await inventory_rows(gateway)
        if len(after) != len(before) or {row["id"]: (_parent(row), row.get("updatedAt")) for row in after} != before:
            raise ValueError("Placement changed during calculation")
        del before, after
    for item in relevant:
        key = item["id"]
        if key not in placement or (not bulk_check and placement[key] != parents[key]):
            detail = await gateway.get_item(key)
            if detail["id"] != key or _parent(detail) != parents[key]:
                raise ValueError("Placement changed during calculation")
            override = detail.get("locationId")
            if key in placement and placement[key] != override:
                raise ValueError("Placement changed during calculation")
            if (
                override
                and override != parents[key]
                and (override not in nodes or parents[key] is None or parents[key] in nodes)
            ):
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
