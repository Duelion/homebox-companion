"""Opt-in MCP request-cost benchmarks. Run with uv run pytest -s tests/benchmark_mcp_reads.py."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from test_mcp_inventory import STAMP, gateway, run


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [50, 500, 5000])
async def test_synthetic_audit_costs(size):
    """Run with pytest -s for timings. Check work and payloads, never machine-specific durations."""
    import time
    from math import ceil

    from homebox_companion.inventory.dispatch import RESULT_BYTES, encoded_size

    rows = [
        {"id": str(i), "name": f"Part {i}", "quantity": 0.5, "createdAt": STAMP, "updatedAt": STAMP}
        for i in range(size)
    ]
    g = gateway(rows)
    peak = active = 0

    async def detail(key):
        nonlocal peak, active
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return {
            **rows[int(key)],
            "entityType": {"isLocation": False},
            "notes": "secret",
            "manufacturer": "Maker",
            "serialNumber": "",
            "modelNumber": "x",
        }

    g.get_item.side_effect = detail

    start = time.perf_counter()
    pages = []
    args = {"select": ["createdAt", "updatedAt"], "page_size": 100}
    while True:
        page = await run(g, "list_items", **args)
        pages.append(encoded_size(page))
        if not page["continuation"]:
            break
        args["continuation"] = page["continuation"]
    assert len(pages) == g.list_items.await_count == ceil(size / 100) and max(pages) < RESULT_BYTES
    g.get_item.assert_not_awaited()
    g.list_locations.assert_not_awaited()
    listed = time.perf_counter()
    g.list_items.reset_mock()
    calendar = await run(g, group_by="createdAt", interval="month")
    assert calendar["buckets"] == {"2026-03": size}
    g.get_item.assert_not_awaited()
    assert g.list_items.await_count == ceil(size / 1000)
    grouped = time.perf_counter()
    g.list_items.reset_mock()
    result = await run(g, metrics=["manufacturer", "modelNumber", "serialNumber", "notes"])
    assert result["metrics"]["notes"]["present"] == size and "secret" not in json.dumps(result)
    assert g.get_item.await_count == size and g.list_items.await_count == ceil(size / 1000)
    assert 1 < peak <= 10
    audited = time.perf_counter()
    g.get_item.reset_mock()
    for i in range(0, size, 50):
        batch = await run(
            g,
            "get_items",
            item_ids=[row["id"] for row in rows[i : i + 50]],
            select=["name", "quantity"],
            presence=["notes"],
        )
        assert batch["complete"] and encoded_size(batch) < RESULT_BYTES and "secret" not in json.dumps(batch)
    assert g.get_item.await_count == size
    g.get_item_path.assert_not_awaited()
    print(
        f"size={size} timeline={listed - start:.3f}s calendar={grouped - listed:.3f}s "
        f"coverage={audited - grouped:.3f}s batches={time.perf_counter() - audited:.3f}s "
        f"max_page={max(pages)} peak={peak}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [50, 500, 5000])
async def test_synthetic_hierarchy_paging_costs(size):
    """Keep the cost of request-local placement visible. Count calls independently of timing."""
    import time
    from math import ceil
    from statistics import median

    from homebox_companion.inventory.dispatch import RESULT_BYTES, encoded_size

    room = "fdd69d47-f026-43a7-af9f-25e3c54326cd"
    rows = [
        {"id": str(i), "name": f"Tool {i}", "parent": {"id": room, "name": "Room"}, "quantity": 1} for i in range(size)
    ]
    g = gateway(rows)
    g.list_locations.return_value = [{"id": room, "name": "Room"}]
    g.get_location_tree = AsyncMock(
        return_value=[{"id": room, "type": "location", "children": [{"id": r["id"], "type": "item"} for r in rows]}]
    )
    for mode, name, args, expected in [
        ("tree", "get_inventory_tree", {"page_size": 100}, size + 1),
        ("location", "list_items", {"page_size": 100, "location_id": room, "select": ["name"]}, size),
        ("structural", "list_items", {"page_size": 100, "structural_parent_id": room, "select": ["name"]}, size),
        ("projection", "list_items", {"page_size": 100, "select": ["physicalLocationId"]}, size),
    ]:
        g.reset_mock()
        seen = set()
        durations = []
        sizes = []
        while True:
            start = time.perf_counter()
            result = await run(g, name, **args)
            durations.append(1000 * (time.perf_counter() - start))
            seen.update(r["id"] for r in result["rows"])
            sizes.append(encoded_size(result))
            if not result["continuation"]:
                break
            args["continuation"] = result["continuation"]
        pages = ceil(expected / 100)
        assert len(seen) == expected and len(durations) == pages and max(sizes) < RESULT_BYTES
        structural = "structural_parent_id" in args
        assert g.get_location_tree.await_count == g.list_locations.await_count == (0 if structural else pages)
        g.get_item.assert_not_awaited()
        scans = ceil(size / 1000)
        extra = scans if "location_id" in args else int(args.get("select") == ["physicalLocationId"])
        assert g.list_items.await_count == pages * (scans + extra)
        calls = g.get_location_tree.await_count + g.list_locations.await_count + g.list_items.await_count
        print(
            f"{name} mode={mode} size={size} calls={calls} total_ms={sum(durations):.2f} "
            f"median_ms={median(durations):.2f} "
            f"p95_ms={sorted(durations)[ceil(pages * 0.95) - 1]:.2f} bytes={sum(sizes)}"
        )

    g.reset_mock()
    start = time.perf_counter()
    totals = await run(g, location_id=room, compact=True)
    assert totals["record_count"] == size and totals["unit_count"] == size
    assert g.list_items.await_count == ceil(size / 1000)
    assert g.list_locations.await_count == g.get_location_tree.await_count == 1
    g.get_item.assert_not_awaited()
    print(
        f"compact size={size} calls={2 + g.list_items.await_count} total_ms={(time.perf_counter() - start) * 1000:.2f}"
    )
